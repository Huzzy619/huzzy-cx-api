"""Read-only readiness checks and cost forecast for one campaign."""

from collections import Counter
from typing import Any

from django.utils import timezone

from apps.campaigns.models import (
    CampaignAudience,
    CampaignContact,
    DialAttempt,
    OutboundCampaign,
)
from apps.campaigns.services.dialling.common import _adapter_for_connection, _setting
from apps.campaigns.services.dialling.eligibility import (
    blocked_numbers,
    has_consent_evidence,
    is_dialable_phone,
    is_dialling_setup_usable,
    is_valid_time_zone,
)
from apps.campaigns.state import OPEN_STATES

# Per-contact rules, in the order the checks are shown:
# code, label, message when nobody fails it, message for those who do.
_CONTACT_CHECKS = (
    (
        "consent",
        "Consent evidence",
        "Every eligible contact has a dated consent reference for this "
        "campaign purpose.",
        "{count} contact(s) will be blocked for missing, future, or "
        "purpose-mismatched consent evidence.",
    ),
    (
        "time_zone",
        "Contact time zones",
        "Every contact has a valid IANA time zone.",
        "{count} contact(s) will be blocked for an invalid or missing IANA time zone.",
    ),
    (
        "phone",
        "Phone numbers",
        "Every contact has an E.164 phone number.",
        "{count} contact(s) will be blocked for an invalid phone number.",
    ),
    (
        "suppression",
        "Opt-outs and suppression",
        "No pending contacts are opted out or suppressed.",
        "{count} contact(s) will be blocked by opt-out or suppression rules.",
    ),
    (
        "attempts",
        "Retry limits",
        "All pending contacts are within the retry limit.",
        "{count} contact(s) are already exhausted, in flight, or not pending.",
    ),
)


def campaign_preview_data(campaign: OutboundCampaign, *, now=None) -> dict[str, Any]:
    now = now or timezone.now()
    contacts = list(
        campaign.contacts.select_related("audience").order_by("priority", "created_at")
    )
    failures, eligible = _screen_contacts(campaign, contacts, now)
    checks = [
        _audience_check(campaign, len(contacts)),
        _setup_check(campaign),
        _schedule_check(campaign),
        *(
            _contact_check(code, label, passed_message, failed_message, failures[code])
            for code, label, passed_message, failed_message in _CONTACT_CHECKS
        ),
        _check(
            "provisional_pricing",
            "Provisional pricing forecast",
            passed=True,
            blocking=False,
            message=(
                "Forecast only; this placeholder rate does not debit credits "
                "or create a charge."
            ),
        ),
        _eligible_check(eligible, len(contacts)),
    ]

    return {
        "campaign_id": campaign.id,
        "status": campaign.status,
        "can_approve": all(check["passed"] for check in checks if check["blocking"]),
        "total_contacts": len(contacts),
        "eligible_contacts": eligible,
        "blocked_contacts": len(contacts) - eligible,
        "invalid_contacts": sum(
            campaign.audiences.values_list("invalid_contacts", flat=True)
        ),
        "checks": checks,
        **_forecast(campaign, eligible),
    }


def _screen_contacts(
    campaign: OutboundCampaign, contacts: list[CampaignContact], now
) -> tuple[Counter, int]:
    """How many contacts fail each rule, and how many pass them all."""

    blocked = blocked_numbers(
        campaign.organisation_id,
        {contact.phone_number for contact in contacts},
        now=now,
    )

    in_flight = set(
        DialAttempt.objects.filter(
            campaign_contact_id__in=[contact.id for contact in contacts],
            status__in=OPEN_STATES,
        ).values_list("campaign_contact_id", flat=True)
    )

    failures: Counter = Counter()
    eligible = 0
    for contact in contacts:
        passed = {
            "consent": has_consent_evidence(
                ref=contact.consent_ref,
                given_at=contact.consent_at,
                purpose=contact.consent_purpose,
                campaign_purpose=campaign.purpose,
                now=now,
            ),
            "time_zone": is_valid_time_zone(contact.time_zone),
            "phone": is_dialable_phone(contact.phone_number),
            "suppression": contact.phone_number not in blocked,
            "attempts": (
                contact.status == CampaignContact.Status.PENDING
                and contact.attempt_count < campaign.attempt_cap
                and contact.id not in in_flight
            ),
        }

        failures.update(code for code, ok in passed.items() if not ok)
        eligible += all(passed.values())

    return failures, eligible


def _check(
    code: str,
    label: str,
    *,
    passed: bool,
    blocking: bool,
    message: str,
    affected: int = 0,
) -> dict[str, Any]:
    return {
        "code": code,
        "label": label,
        "passed": passed,
        "blocking": blocking,
        "message": message,
        "affected_contacts": affected,
    }


def _contact_check(
    code: str, label: str, passed_message: str, failed_message: str, failed: int
) -> dict[str, Any]:
    message = failed_message.format(count=failed) if failed else passed_message
    return _check(
        code,
        label,
        passed=not failed,
        blocking=False,
        message=message,
        affected=failed,
    )


def _audience_check(campaign: OutboundCampaign, total: int) -> dict[str, Any]:
    ready = campaign.audiences.filter(
        status=CampaignAudience.Status.READY, total_contacts__gt=0
    ).exists()
    message = "Stage a non-empty audience before approval."

    if ready:
        message = "A non-empty, ready audience is staged."

    return _check(
        "audience",
        "Audience",
        passed=ready,
        blocking=True,
        message=message,
        affected=0 if ready else total,
    )


def _setup_check(campaign: OutboundCampaign) -> dict[str, Any]:
    agent = campaign.voice_agent
    channel = campaign.channel_connection
    setup_ok = (
        is_dialling_setup_usable(campaign)
        and agent is not None
        and agent.contact_centre_id == campaign.contact_centre_id
        and channel.organisation_id == campaign.organisation_id
    )

    # Asked even when the setup fails: an unknown provider must still surface.
    outbound_supported = _adapter_for_connection(channel).capabilities().outbound_calls
    passed = setup_ok and outbound_supported
    message = (
        "Choose a valid purpose, active published agent, and active "
        "outbound-capable channel in this contact centre."
    )

    if passed:
        message = (
            "Purpose, pinned published agent version, and active outbound "
            "channel are eligible."
        )

    return _check(
        "purpose_agent_channel",
        "Purpose, agent, and channel",
        passed=passed,
        blocking=True,
        message=message,
    )


def _schedule_check(campaign: OutboundCampaign) -> dict[str, Any]:
    start = campaign.scheduled_start
    end = campaign.scheduled_end
    times_aware = (start is None or timezone.is_aware(start)) and (
        end is None or timezone.is_aware(end)
    )
    passed = (
        campaign.contact_hours_end > campaign.contact_hours_start
        and times_aware
        and not (start and end and end < start)
    )

    message = (
        "Contact hours must be ordered and scheduled times must "
        "include a valid ordered window."
    )

    if passed:
        message = "Schedule and contact-hour limits are valid."

    return _check(
        "schedule",
        "Schedule and contact hours",
        passed=passed,
        blocking=True,
        message=message,
    )


def _eligible_check(eligible: int, total: int) -> dict[str, Any]:
    message = "No contacts currently satisfy the dialing rules."

    if eligible:
        message = f"{eligible} contact(s) are eligible to dial."

    return _check(
        "eligible_contacts",
        "Eligible contacts",
        passed=eligible > 0,
        blocking=True,
        message=message,
        affected=total - eligible,
    )


def _forecast(campaign: OutboundCampaign, eligible: int) -> dict[str, Any]:
    rate = int(_setting("CAMPAIGN_PROVISIONAL_CREDITS_PER_CONNECTED_MINUTE", 10))
    minutes = campaign.estimated_minutes_per_attempt
    return {
        "expected_charge_credits": eligible * minutes * rate,
        "retry_ceiling_credits": (eligible * campaign.attempt_cap * minutes * rate),
        "rate_credits_per_connected_minute": rate,
        "estimated_minutes_per_attempt": minutes,
        "pricing_status": "provisional",
        "pricing_note": (
            f"Forecast only: {rate} credits per connected minute and "
            f"{minutes} minutes per attempt. No credits are reserved or charged; "
            "actual campaign PSTN pricing is not configured."
        ),
    }
