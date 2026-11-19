"""
Campaign lifecycle:
create, preview, approve, schedule, start/pause/resume, complete/cancel.
"""

import logging
import re
from datetime import datetime
from datetime import time as time_type
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db.models import Q
from django.utils import timezone

from apps.campaigns.models import (
    CampaignAudience,
    CampaignContact,
    ContactPreference,
    DialAttempt,
    OutboundCampaign,
    SuppressionEntry,
)
from apps.campaigns.services.dialler_common import (
    _adapter_for_connection,
    _audit,
    _setting,
)
from apps.campaigns.state import OPEN_STATES
from apps.common.db import atomic_core
from apps.common.exceptions import ValidationError
from apps.common.outbox import write_outbox_event
from apps.common.tenancy import assert_same_organisation
from apps.contact_centres.models import ChannelConnection

logger = logging.getLogger(__name__)


def _dt_iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


# ---------------------------------------------------------------------------
# Campaign lifecycle
# ---------------------------------------------------------------------------


@atomic_core
def create_campaign(
    *,
    organisation,
    contact_centre,
    channel_connection,
    name: str,
    voice_agent,
    purpose: str = OutboundCampaign.Purpose.SERVICE,
    description: str = "",
    scheduled_start=None,
    scheduled_end=None,
    contact_hours_start=None,
    contact_hours_end=None,
    max_calls_per_minute: int = 60,
    max_concurrent_calls: int = 25,
    attempt_cap: int = 3,
    retry_after_seconds: int = 300,
    estimated_minutes_per_attempt: int = 3,
    workflow_definition=None,
    actor=None,
) -> OutboundCampaign:
    if voice_agent is None:
        raise ValidationError(
            "Outbound campaigns require a specialized voice agent to place dials."
        )
    assert_same_organisation(
        organisation=organisation,
        objects=[
            ("contact_centre", contact_centre),
            ("channel_connection", channel_connection),
            ("voice_agent", voice_agent),
        ],
    )
    version = getattr(voice_agent, "active_version", None)
    if (
        voice_agent.status != voice_agent.Status.ACTIVE
        or version is None
        or version.voice_agent_id != voice_agent.id
        or version.status != version.Status.PUBLISHED
        or version.published_at is None
    ):
        raise ValidationError(
            "Campaigns require an active voice agent with a published version."
        )
    if voice_agent.contact_centre_id != contact_centre.id:
        raise ValidationError(
            "The voice agent must belong to the selected contact centre."
        )
    if channel_connection.contact_centre_id != contact_centre.id:
        raise ValidationError("The channel must belong to the selected contact centre.")
    if channel_connection.channel != ChannelConnection.Channel.VOICE:
        raise ValidationError("Outbound campaigns require a voice channel.")
    if purpose not in OutboundCampaign.Purpose.values:
        raise ValidationError("A valid campaign purpose is required.")
    if not 1 <= estimated_minutes_per_attempt <= 60:
        raise ValidationError("Estimated minutes per attempt must be between 1 and 60.")
    if not 1 <= attempt_cap <= 32767:
        raise ValidationError("Maximum attempts must be between 1 and 32767.")
    hours_start = contact_hours_start or time_type(9, 0)
    hours_end = contact_hours_end or time_type(17, 0)
    if hours_end <= hours_start:
        raise ValidationError("Contact-hour end must be later than contact-hour start.")
    if (scheduled_start is not None and not timezone.is_aware(scheduled_start)) or (
        scheduled_end is not None and not timezone.is_aware(scheduled_end)
    ):
        raise ValidationError("Scheduled times must include a time zone.")
    if scheduled_start and scheduled_end and scheduled_end < scheduled_start:
        raise ValidationError("scheduled_end must not precede scheduled_start.")
    campaign = OutboundCampaign.objects.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        voice_agent=voice_agent,
        voice_agent_version=version,
        workflow_definition=workflow_definition,
        name=name,
        description=description,
        purpose=purpose,
        scheduled_start=scheduled_start,
        scheduled_end=scheduled_end,
        contact_hours_start=hours_start,
        contact_hours_end=hours_end,
        max_calls_per_minute=max_calls_per_minute,
        max_concurrent_calls=max_concurrent_calls,
        attempt_cap=attempt_cap,
        retry_after_seconds=retry_after_seconds,
        estimated_minutes_per_attempt=estimated_minutes_per_attempt,
    )
    write_outbox_event(
        organisation=organisation,
        aggregate_type="campaign",
        aggregate_id=campaign.id,
        event_type="campaign.created",
        payload={"name": campaign.name},
    )
    _audit(organisation, actor, "campaign.created", campaign, {"name": name})
    return campaign


def _campaign_preview_data(campaign: OutboundCampaign, *, now=None) -> dict[str, Any]:
    now = now or timezone.now()
    contacts = list(
        campaign.contacts.select_related("audience").order_by("priority", "created_at")
    )
    phones = {contact.phone_number for contact in contacts}
    opted_out = set(
        ContactPreference.objects.filter(
            organisation_id=campaign.organisation_id,
            phone_number__in=phones,
            allow_calls=False,
        ).values_list("phone_number", flat=True)
    )
    suppressed = set(
        SuppressionEntry.objects.filter(
            organisation_id=campaign.organisation_id,
            phone_number__in=phones,
            is_active=True,
        )
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        .values_list("phone_number", flat=True)
    )
    agent = campaign.voice_agent
    version = campaign.voice_agent_version
    channel = campaign.channel_connection
    campaign_setup_ok = (
        campaign.purpose in OutboundCampaign.Purpose.values
        and agent is not None
        and agent.status == agent.Status.ACTIVE
        and agent.contact_centre_id == campaign.contact_centre_id
        and version is not None
        and version.voice_agent_id == campaign.voice_agent_id
        and version.status in {version.Status.PUBLISHED, version.Status.ARCHIVED}
        and version.published_at is not None
        and channel.is_active
        and channel.channel == ChannelConnection.Channel.VOICE
        and channel.contact_centre_id == campaign.contact_centre_id
        and channel.organisation_id == campaign.organisation_id
    )
    outbound_supported = _adapter_for_connection(channel).capabilities().outbound_calls
    scheduled_times_aware = (
        campaign.scheduled_start is None or timezone.is_aware(campaign.scheduled_start)
    ) and (campaign.scheduled_end is None or timezone.is_aware(campaign.scheduled_end))
    window_ok = (
        campaign.contact_hours_end > campaign.contact_hours_start
        and scheduled_times_aware
        and not (
            campaign.scheduled_start
            and campaign.scheduled_end
            and campaign.scheduled_end < campaign.scheduled_start
        )
    )
    ready_audience = campaign.audiences.filter(
        status=CampaignAudience.Status.READY, total_contacts__gt=0
    ).exists()

    blocked_reasons = {
        "consent": 0,
        "time_zone": 0,
        "phone": 0,
        "suppression": 0,
        "attempts": 0,
    }
    open_contact_ids = set(
        DialAttempt.objects.filter(
            campaign_contact_id__in=[contact.id for contact in contacts],
            status__in=OPEN_STATES,
        ).values_list("campaign_contact_id", flat=True)
    )
    eligible = 0
    for contact in contacts:
        consent_ok = bool(
            contact.consent_ref.strip()
            and contact.consent_at
            and timezone.is_aware(contact.consent_at)
            and contact.consent_at <= now
            and contact.consent_purpose == campaign.purpose
        )
        if not consent_ok:
            blocked_reasons["consent"] += 1
        try:
            ZoneInfo(contact.time_zone)
            zone_ok = bool(contact.time_zone.strip())
        except ZoneInfoNotFoundError, ValueError:
            zone_ok = False
        if not zone_ok:
            blocked_reasons["time_zone"] += 1
        phone_ok = bool(re.fullmatch(r"\+[1-9]\d{6,14}", contact.phone_number))
        if not phone_ok:
            blocked_reasons["phone"] += 1
        suppression_ok = (
            contact.phone_number not in opted_out
            and contact.phone_number not in suppressed
        )
        if not suppression_ok:
            blocked_reasons["suppression"] += 1
        attempts_ok = (
            contact.status == CampaignContact.Status.PENDING
            and contact.attempt_count < campaign.attempt_cap
            and contact.id not in open_contact_ids
        )
        if not attempts_ok:
            blocked_reasons["attempts"] += 1
        if consent_ok and zone_ok and phone_ok and suppression_ok and attempts_ok:
            eligible += 1

    checks = [
        {
            "code": "audience",
            "label": "Audience",
            "passed": ready_audience,
            "blocking": True,
            "message": (
                "A non-empty, ready audience is staged."
                if ready_audience
                else "Stage a non-empty audience before approval."
            ),
            "affected_contacts": 0 if ready_audience else len(contacts),
        },
        {
            "code": "purpose_agent_channel",
            "label": "Purpose, agent, and channel",
            "passed": campaign_setup_ok and outbound_supported,
            "blocking": True,
            "message": (
                "Purpose, pinned published agent version, and active outbound "
                "channel are eligible."
                if campaign_setup_ok and outbound_supported
                else (
                    "Choose a valid purpose, active published agent, and active "
                    "outbound-capable channel in this contact centre."
                )
            ),
            "affected_contacts": 0,
        },
        {
            "code": "schedule",
            "label": "Schedule and contact hours",
            "passed": window_ok,
            "blocking": True,
            "message": (
                "Schedule and contact-hour limits are valid."
                if window_ok
                else (
                    "Contact hours must be ordered and scheduled times must "
                    "include a valid ordered window."
                )
            ),
            "affected_contacts": 0,
        },
        {
            "code": "consent",
            "label": "Consent evidence",
            "passed": blocked_reasons["consent"] == 0,
            "blocking": False,
            "message": (
                "Every eligible contact has a dated consent reference for this "
                "campaign purpose."
                if blocked_reasons["consent"] == 0
                else (
                    f"{blocked_reasons['consent']} contact(s) will be blocked "
                    "for missing, future, or purpose-mismatched consent evidence."
                )
            ),
            "affected_contacts": blocked_reasons["consent"],
        },
        {
            "code": "time_zone",
            "label": "Contact time zones",
            "passed": blocked_reasons["time_zone"] == 0,
            "blocking": False,
            "message": (
                "Every contact has a valid IANA time zone."
                if blocked_reasons["time_zone"] == 0
                else (
                    f"{blocked_reasons['time_zone']} contact(s) will be blocked "
                    "for an invalid or missing IANA time zone."
                )
            ),
            "affected_contacts": blocked_reasons["time_zone"],
        },
        {
            "code": "phone",
            "label": "Phone numbers",
            "passed": blocked_reasons["phone"] == 0,
            "blocking": False,
            "message": (
                "Every contact has an E.164 phone number."
                if blocked_reasons["phone"] == 0
                else (
                    f"{blocked_reasons['phone']} contact(s) will be blocked "
                    "for an invalid phone number."
                )
            ),
            "affected_contacts": blocked_reasons["phone"],
        },
        {
            "code": "suppression",
            "label": "Opt-outs and suppression",
            "passed": blocked_reasons["suppression"] == 0,
            "blocking": False,
            "message": (
                "No pending contacts are opted out or suppressed."
                if blocked_reasons["suppression"] == 0
                else (
                    f"{blocked_reasons['suppression']} contact(s) will be "
                    "blocked by opt-out or suppression rules."
                )
            ),
            "affected_contacts": blocked_reasons["suppression"],
        },
        {
            "code": "attempts",
            "label": "Retry limits",
            "passed": blocked_reasons["attempts"] == 0,
            "blocking": False,
            "message": (
                "All pending contacts are within the retry limit."
                if blocked_reasons["attempts"] == 0
                else (
                    f"{blocked_reasons['attempts']} contact(s) are already "
                    "exhausted, in flight, or not pending."
                )
            ),
            "affected_contacts": blocked_reasons["attempts"],
        },
        {
            "code": "provisional_pricing",
            "label": "Provisional pricing forecast",
            "passed": True,
            "blocking": False,
            "message": (
                "Forecast only; this placeholder rate does not debit credits "
                "or create a charge."
            ),
            "affected_contacts": 0,
        },
        {
            "code": "eligible_contacts",
            "label": "Eligible contacts",
            "passed": eligible > 0,
            "blocking": True,
            "message": (
                f"{eligible} contact(s) are eligible to dial."
                if eligible
                else "No contacts currently satisfy the dialing rules."
            ),
            "affected_contacts": len(contacts) - eligible,
        },
    ]
    rate = int(_setting("CAMPAIGN_PROVISIONAL_CREDITS_PER_CONNECTED_MINUTE", 10))
    minutes = campaign.estimated_minutes_per_attempt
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


def _campaign_gate_errors(campaign: OutboundCampaign) -> list[str]:
    preview = _campaign_preview_data(campaign)
    return [
        check["message"]
        for check in preview["checks"]
        if check["blocking"] and not check["passed"]
    ]


async def preview_campaign(*, campaign: OutboundCampaign) -> dict[str, Any]:
    """Read-only readiness checks — no transaction needed."""

    locked = await OutboundCampaign.objects.select_related(
        "organisation",
        "contact_centre",
        "channel_connection",
        "voice_agent",
        "voice_agent_version",
    ).aget(pk=campaign.pk)
    # Heavy sync aggregation shared with gate errors inside other cores.
    from asgiref.sync import sync_to_async

    return await sync_to_async(_campaign_preview_data, thread_sensitive=True)(locked)


@atomic_core
def approve_campaign(*, campaign: OutboundCampaign, actor=None) -> OutboundCampaign:
    locked = (
        OutboundCampaign.objects.select_related("channel_connection")
        .select_for_update()
        .get(pk=campaign.pk)
    )
    if locked.status == OutboundCampaign.Status.APPROVED:
        return locked
    if locked.status != OutboundCampaign.Status.DRAFT:
        raise ValidationError(
            "Only a draft campaign can be approved.",
            current_status=locked.status,
        )
    errors = _campaign_gate_errors(locked)
    if errors:
        raise ValidationError("; ".join(errors), reasons=errors)

    locked.status = OutboundCampaign.Status.APPROVED
    locked.approved_at = timezone.now()
    if actor is not None:
        locked.approved_by_id = getattr(actor, "user_id", None) or getattr(
            actor, "id", None
        )
    locked.save(update_fields=["status", "approved_at", "approved_by", "updated_at"])
    write_outbox_event(
        organisation=locked.organisation,
        aggregate_type="campaign",
        aggregate_id=locked.id,
        event_type="campaign.approved",
        payload={"approved_by": str(locked.approved_by_id or "")},
    )
    _audit(locked.organisation, actor, "campaign.approved", locked)
    return locked


@atomic_core
def schedule_campaign(
    *,
    campaign: OutboundCampaign,
    scheduled_start=None,
    scheduled_end=None,
    actor=None,
) -> OutboundCampaign:
    locked = OutboundCampaign.objects.select_for_update().get(pk=campaign.pk)
    if locked.status not in {
        OutboundCampaign.Status.APPROVED,
        OutboundCampaign.Status.SCHEDULED,
    }:
        raise ValidationError(
            "Only an approved campaign can be scheduled.",
            current_status=locked.status,
        )
    if (scheduled_start is not None and not timezone.is_aware(scheduled_start)) or (
        scheduled_end is not None and not timezone.is_aware(scheduled_end)
    ):
        raise ValidationError("Scheduled times must include a time zone.")
    if scheduled_start and scheduled_end and scheduled_end < scheduled_start:
        raise ValidationError("scheduled_end must not precede scheduled_start.")
    locked.scheduled_start = scheduled_start
    locked.scheduled_end = scheduled_end
    locked.status = OutboundCampaign.Status.SCHEDULED
    locked.save(
        update_fields=[
            "scheduled_start",
            "scheduled_end",
            "status",
            "updated_at",
        ]
    )
    write_outbox_event(
        organisation=locked.organisation,
        aggregate_type="campaign",
        aggregate_id=locked.id,
        event_type="campaign.scheduled",
        payload={
            "scheduled_start": _dt_iso(locked.scheduled_start),
            "scheduled_end": _dt_iso(locked.scheduled_end),
        },
    )
    _audit(locked.organisation, actor, "campaign.scheduled", locked)
    return locked


@atomic_core
def start_campaign(*, campaign: OutboundCampaign, actor=None) -> OutboundCampaign:
    locked = OutboundCampaign.objects.select_for_update().get(pk=campaign.pk)
    if locked.status not in {
        OutboundCampaign.Status.APPROVED,
        OutboundCampaign.Status.SCHEDULED,
    }:
        raise ValidationError(
            "Campaign cannot start from its current status.",
            current_status=locked.status,
        )
    errors = _campaign_gate_errors(locked)
    if errors:
        raise ValidationError("; ".join(errors), reasons=errors)
    now = timezone.now()
    if locked.scheduled_start and now < locked.scheduled_start:
        raise ValidationError("Campaign has not reached its scheduled start.")
    if locked.scheduled_end and now >= locked.scheduled_end:
        raise ValidationError("Campaign scheduling window has passed.")
    locked.status = OutboundCampaign.Status.RUNNING
    locked.run_started_at = now
    locked.run_finished_at = None
    locked.pause_reason = ""
    locked.save(
        update_fields=[
            "status",
            "run_started_at",
            "run_finished_at",
            "pause_reason",
            "updated_at",
        ]
    )
    write_outbox_event(
        organisation=locked.organisation,
        aggregate_type="campaign",
        aggregate_id=locked.id,
        event_type="campaign.started",
        payload={"run_started_at": now.isoformat()},
    )
    _audit(locked.organisation, actor, "campaign.started", locked)
    return locked


@atomic_core
def pause_campaign(*, campaign: OutboundCampaign, reason: str = "") -> OutboundCampaign:
    locked = OutboundCampaign.objects.select_for_update().get(pk=campaign.pk)
    if locked.status != OutboundCampaign.Status.RUNNING:
        raise ValidationError(
            "Only a running campaign can be paused.",
            current_status=locked.status,
        )
    locked.status = OutboundCampaign.Status.PAUSED
    locked.pause_reason = reason
    locked.save(update_fields=["status", "pause_reason", "updated_at"])
    write_outbox_event(
        organisation=locked.organisation,
        aggregate_type="campaign",
        aggregate_id=locked.id,
        event_type="campaign.paused",
        payload={"reason": reason},
    )
    _audit(locked.organisation, None, "campaign.paused", locked, {"reason": reason})
    return locked


@atomic_core
def resume_campaign(*, campaign: OutboundCampaign) -> OutboundCampaign:
    locked = OutboundCampaign.objects.select_for_update().get(pk=campaign.pk)
    if locked.status != OutboundCampaign.Status.PAUSED:
        raise ValidationError(
            "Only a paused campaign can be resumed.",
            current_status=locked.status,
        )
    locked.status = OutboundCampaign.Status.RUNNING
    locked.pause_reason = ""
    locked.save(update_fields=["status", "pause_reason", "updated_at"])
    write_outbox_event(
        organisation=locked.organisation,
        aggregate_type="campaign",
        aggregate_id=locked.id,
        event_type="campaign.resumed",
        payload={},
    )
    _audit(locked.organisation, None, "campaign.resumed", locked)
    return locked


@atomic_core
def complete_campaign(*, campaign: OutboundCampaign, actor=None) -> OutboundCampaign:
    locked = OutboundCampaign.objects.select_for_update().get(pk=campaign.pk)
    if locked.status in {
        OutboundCampaign.Status.COMPLETED,
        OutboundCampaign.Status.CANCELLED,
    }:
        return locked
    locked.status = OutboundCampaign.Status.COMPLETED
    locked.run_finished_at = timezone.now()
    locked.save(update_fields=["status", "run_finished_at", "updated_at"])
    write_outbox_event(
        organisation=locked.organisation,
        aggregate_type="campaign",
        aggregate_id=locked.id,
        event_type="campaign.completed",
        payload={"run_finished_at": _dt_iso(locked.run_finished_at)},
    )
    _audit(locked.organisation, actor, "campaign.completed", locked)
    return locked


@atomic_core
def cancel_campaign(*, campaign: OutboundCampaign, actor=None) -> OutboundCampaign:
    locked = OutboundCampaign.objects.select_for_update().get(pk=campaign.pk)
    if locked.status == OutboundCampaign.Status.CANCELLED:
        return locked
    locked.status = OutboundCampaign.Status.CANCELLED
    locked.cancelled_at = timezone.now()
    locked.run_finished_at = locked.cancelled_at
    locked.save(
        update_fields=[
            "status",
            "cancelled_at",
            "run_finished_at",
            "updated_at",
        ]
    )
    write_outbox_event(
        organisation=locked.organisation,
        aggregate_type="campaign",
        aggregate_id=locked.id,
        event_type="campaign.cancelled",
        payload={},
    )
    _audit(locked.organisation, actor, "campaign.cancelled", locked)
    return locked
