"""Campaign board, cost estimate, results funnel, limits and test call (S32)."""

from __future__ import annotations

from collections import Counter
from datetime import time
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db.models import Count, Q
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.campaigns.models import CampaignContact, DialAttempt, OutboundCampaign
from apps.campaigns.services.dialling.common import _audit, _setting
from apps.campaigns.services.dialling.engine import _dial, _reserve_attempt
from apps.campaigns.services.overview.preview import campaign_preview_data
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.phone import normalise_phone

REACHED = {DialAttempt.Status.CONNECTED, DialAttempt.Status.COMPLETED}
EDITABLE = {
    OutboundCampaign.Status.DRAFT,
    OutboundCampaign.Status.APPROVED,
    OutboundCampaign.Status.SCHEDULED,
    OutboundCampaign.Status.PAUSED,
}


def _campaign_qs(organisation_id):
    return OutboundCampaign.objects.filter(
        organisation_id=organisation_id
    ).select_related(
        "organisation",
        "contact_centre",
        "channel_connection",
        "voice_agent",
        "voice_agent_version",
    )


async def _load(organisation_id, campaign_id) -> OutboundCampaign:
    row = await _campaign_qs(organisation_id).filter(pk=campaign_id).afirst()
    if row is None:
        raise NotFoundError("Campaign not found.")

    return row


# ---------------------------------------------------------------------------
# Board (STUDIO-60)
# ---------------------------------------------------------------------------


def _board(organisation_id, *, page: int, page_size: int, q: str, status: str) -> dict:
    """One page of the campaign list, with contact counts, progress and owner.

    Each figure is one grouped query for the whole page. The owner is whoever the
    audit log says created the campaign.
    """

    qs = _campaign_qs(organisation_id).order_by("-created_at", "id")

    if q.strip():
        qs = qs.filter(name__icontains=q.strip())
    if status.strip():
        qs = qs.filter(status=status.strip())

    count = qs.count()
    rows = list(qs[(page - 1) * page_size : page * page_size])
    ids = [row.id for row in rows]
    sizes = dict(
        CampaignContact.objects.filter(campaign_id__in=ids)
        .values("campaign_id")
        .annotate(n=Count("id"))
        .values_list("campaign_id", "n")
    )

    progress: dict[Any, dict[str, int]] = {}
    for item in (
        DialAttempt.objects.filter(campaign_id__in=ids)
        .values("campaign_id")
        .annotate(
            dialled=Count("campaign_contact_id", distinct=True),
            reached=Count(
                "campaign_contact_id",
                distinct=True,
                filter=Q(status__in=REACHED) | Q(connected_at__isnull=False),
            ),
            completed=Count(
                "campaign_contact_id",
                distinct=True,
                filter=Q(status=DialAttempt.Status.COMPLETED),
            ),
            failed=Count("id", filter=Q(status=DialAttempt.Status.FAILED)),
        )
    ):
        progress[item["campaign_id"]] = item

    owners: dict[str, str] = {}

    events = AuditEvent.objects.filter(
        organisation_id=organisation_id,
        action="campaign.created",
        resource_id__in=[str(i) for i in ids],
    ).values_list("resource_id", "actor_id")

    actor_ids = {actor for _, actor in events if actor}

    from apps.identity.models import User

    names = {
        str(user.id): user.full_name or user.email
        for user in User.objects.filter(id__in=actor_ids)
    }
    for resource_id, actor in events:
        owners[resource_id] = names.get(actor, "")

    items = []
    for row in rows:
        stats = progress.get(row.id, {})
        version = row.voice_agent_version
        items.append(
            {
                "id": str(row.id),
                "name": row.name,
                "status": row.status,
                "purpose": row.purpose,
                "channel": row.channel_connection.inbound_number
                if row.channel_connection
                else "",
                "agent_name": row.voice_agent.name if row.voice_agent else "",
                "agent_version": version.version if version else None,
                "audience_size": sizes.get(row.id, 0),
                "dialled": stats.get("dialled", 0),
                "reached": stats.get("reached", 0),
                "completed": stats.get("completed", 0),
                "failed": stats.get("failed", 0),
                "scheduled_start": row.scheduled_start.isoformat()
                if row.scheduled_start
                else None,
                "scheduled_end": row.scheduled_end.isoformat()
                if row.scheduled_end
                else None,
                "owner": owners.get(str(row.id)) or None,
                "created_at": row.created_at.isoformat(),
            }
        )

    return {"items": items, "count": count, "page": page, "page_size": page_size}


async def campaign_board(
    organisation_id,
    *,
    page: int = 1,
    page_size: int = 25,
    q: str = "",
    status: str = "",
) -> dict:
    page = max(1, page)
    page_size = max(1, min(page_size, 100))
    return await sync_to_async(_board, thread_sensitive=True)(
        organisation_id, page=page, page_size=page_size, q=q or "", status=status or ""
    )


# ---------------------------------------------------------------------------
# Estimate and contact-hour windows (STUDIO-61/62)
# ---------------------------------------------------------------------------


def _local_window(campaign: OutboundCampaign, now) -> list[dict[str, Any]]:
    zones = Counter(
        campaign.contacts.filter(status=CampaignContact.Status.PENDING).values_list(
            "time_zone", flat=True
        )
    )

    out = []
    for name, contacts in zones.most_common(12):
        try:
            local = now.astimezone(ZoneInfo(name))
        except ZoneInfoNotFoundError, ValueError:
            out.append(
                {
                    "time_zone": name or "(missing)",
                    "contacts": contacts,
                    "local_time": None,
                    "in_window": False,
                }
            )
            continue

        start, end = campaign.contact_hours_start, campaign.contact_hours_end
        out.append(
            {
                "time_zone": name,
                "contacts": contacts,
                "local_time": local.strftime("%H:%M"),
                "in_window": start <= local.time() < end,
            }
        )

    return out


def _estimate(campaign: OutboundCampaign) -> dict[str, Any]:
    preview = campaign_preview_data(campaign)
    rate = int(_setting("CAMPAIGN_PROVISIONAL_CREDITS_PER_CONNECTED_MINUTE", 10))
    naira_per_credit = Decimal(
        str(getattr(settings, "LAGO_WALLET_RATE_AMOUNT", "1") or "1")
    )
    expected = int(preview["expected_charge_credits"])
    ceiling = int(preview["retry_ceiling_credits"])
    now = timezone.now()

    return {
        "campaign_id": str(campaign.id),
        "eligible_contacts": preview["eligible_contacts"],
        "total_contacts": preview["total_contacts"],
        "minutes_per_attempt": campaign.estimated_minutes_per_attempt,
        "attempt_cap": campaign.attempt_cap,
        "credits_per_connected_minute": rate,
        "naira_per_credit": str(naira_per_credit),
        "expected_credits": expected,
        "ceiling_credits": ceiling,
        "expected_ngn": str((naira_per_credit * expected).quantize(Decimal("0.01"))),
        "ceiling_ngn": str((naira_per_credit * ceiling).quantize(Decimal("0.01"))),
        "contact_hours_start": campaign.contact_hours_start.strftime("%H:%M"),
        "contact_hours_end": campaign.contact_hours_end.strftime("%H:%M"),
        "max_calls_per_minute": campaign.max_calls_per_minute,
        "max_concurrent_calls": campaign.max_concurrent_calls,
        "windows": _local_window(campaign, now),
        "pricing_status": "provisional",
        "pricing_note": (
            f"Estimate only: {rate} credits per connected minute × "
            f"{campaign.estimated_minutes_per_attempt} minutes per eligible contact; "
            f"₦{naira_per_credit} per credit from the wallet rate. "
            "No credits are reserved; actual PSTN pricing is not configured yet."
        ),
    }


async def campaign_estimate(*, organisation_id, campaign_id) -> dict[str, Any]:
    campaign = await _load(organisation_id, campaign_id)
    return await sync_to_async(_estimate, thread_sensitive=True)(campaign)


@atomic_core
def update_limits(
    *, organisation_id, campaign_id, data: dict[str, Any], actor=None
) -> OutboundCampaign:
    """Change calling hours and pace before a campaign starts."""

    campaign = (
        OutboundCampaign.objects.select_for_update()
        .filter(pk=campaign_id, organisation_id=organisation_id)
        .select_related("organisation")
        .first()
    )
    if campaign is None:
        raise NotFoundError("Campaign not found.")

    if campaign.status not in EDITABLE:
        raise ValidationError(
            "Limits can't change once the campaign is running, finished or cancelled."
        )

    start: time = data.get("contact_hours_start") or campaign.contact_hours_start
    end: time = data.get("contact_hours_end") or campaign.contact_hours_end
    if end <= start:
        raise ValidationError("Contact hours must end after they start.")

    campaign.contact_hours_start = start
    campaign.contact_hours_end = end
    for key in ("max_calls_per_minute", "max_concurrent_calls"):
        if data.get(key) is not None:
            if int(data[key]) < 1:
                raise ValidationError("Limits must be at least 1.")
            setattr(campaign, key, int(data[key]))

    campaign.save(
        update_fields=[
            "contact_hours_start",
            "contact_hours_end",
            "max_calls_per_minute",
            "max_concurrent_calls",
            "updated_at",
        ]
    )

    _audit(
        campaign.organisation,
        actor,
        "campaign.limits_updated",
        campaign,
        {
            "contact_hours": f"{start:%H:%M}-{end:%H:%M}",
            "max_calls_per_minute": campaign.max_calls_per_minute,
            "max_concurrent_calls": campaign.max_concurrent_calls,
        },
    )

    return campaign


# ---------------------------------------------------------------------------
# Results funnel (STUDIO-64)
# ---------------------------------------------------------------------------


def _funnel(campaign: OutboundCampaign) -> dict[str, Any]:
    attempts = DialAttempt.objects.filter(campaign=campaign)
    contacts = campaign.contacts.count()
    dialled = attempts.values("campaign_contact_id").distinct().count()

    reached = (
        attempts.filter(Q(status__in=REACHED) | Q(connected_at__isnull=False))
        .values("campaign_contact_id")
        .distinct()
        .count()
    )

    completed = (
        attempts.filter(status=DialAttempt.Status.COMPLETED)
        .values("campaign_contact_id")
        .distinct()
        .count()
    )

    resolved = (
        attempts.filter(interaction__disposition_code="resolved")
        .values("campaign_contact_id")
        .distinct()
        .count()
    )

    dispositions = Counter(
        code or "none"
        for code in attempts.filter(interaction__isnull=False).values_list(
            "interaction__disposition_code", flat=True
        )
    )

    statuses = Counter(attempts.values_list("status", flat=True))

    return {
        "campaign_id": str(campaign.id),
        "status": campaign.status,
        "contacts": contacts,
        "dialled": dialled,
        "reached": reached,
        "completed": completed,
        "resolved": resolved,
        "attempts": sum(statuses.values()),
        "by_disposition": [
            {"code": code, "count": n} for code, n in dispositions.most_common()
        ],
        "by_status": [{"status": s, "count": n} for s, n in statuses.most_common()],
        "updated_at": timezone.now().isoformat(),
    }


async def campaign_funnel(*, organisation_id, campaign_id) -> dict[str, Any]:
    campaign = await _load(organisation_id, campaign_id)
    return await sync_to_async(_funnel, thread_sensitive=True)(campaign)


async def contact_detail(*, organisation_id, campaign_id, contact_id) -> dict[str, Any]:
    """One contact with every attempt to reach them."""

    contact = await CampaignContact.objects.filter(
        pk=contact_id, campaign_id=campaign_id, organisation_id=organisation_id
    ).afirst()
    if contact is None:
        raise NotFoundError("Contact not found.")

    attempts = [
        {
            "id": str(a.id),
            "attempt_number": a.attempt_number,
            "status": a.status,
            "error_code": a.error_code,
            "error_message": a.error_message,
            "interaction_id": str(a.interaction_id) if a.interaction_id else None,
            "disposition": (a.interaction.disposition_code if a.interaction else "")
            or "",
            "connected_at": a.connected_at.isoformat() if a.connected_at else None,
            "ended_at": a.ended_at.isoformat() if a.ended_at else None,
            "created_at": a.created_at.isoformat(),
        }
        async for a in DialAttempt.objects.filter(campaign_contact=contact)
        .select_related("interaction")
        .order_by("created_at")
    ]

    return {
        "id": str(contact.id),
        "phone_number": contact.phone_number,
        "name": (contact.attributes or {}).get("name") or "",
        "attributes": contact.attributes or {},
        "consent_ref": contact.consent_ref,
        "consent_at": contact.consent_at.isoformat() if contact.consent_at else None,
        "time_zone": contact.time_zone,
        "status": contact.status,
        "attempt_count": contact.attempt_count,
        "finished_reason": contact.finished_reason,
        "next_available_at": contact.next_available_at.isoformat()
        if contact.next_available_at
        else None,
        "attempts": attempts,
    }


# ---------------------------------------------------------------------------
# Test call to self (STUDIO-63)
# ---------------------------------------------------------------------------


@atomic_core
def _reserve_test_call(*, organisation_id, campaign_id, phone: str, actor):
    campaign = (
        _campaign_qs(organisation_id)
        .select_for_update(of=("self",))
        .filter(pk=campaign_id)
        .first()
    )
    if campaign is None:
        raise NotFoundError("Campaign not found.")

    if campaign.status in {
        OutboundCampaign.Status.COMPLETED,
        OutboundCampaign.Status.CANCELLED,
    }:
        raise ValidationError("This campaign has finished.")

    if not campaign.voice_agent_version_id:
        raise ValidationError("Pin a published agent version before a test call.")
    if not campaign.channel_connection.is_active:
        raise ValidationError("The campaign's voice channel is not active.")

    # Not linked to the campaign: test calls never count in its results or attempts.
    plan = _reserve_attempt(
        organisation=campaign.organisation,
        connection=campaign.channel_connection,
        target_number=phone,
        metadata={
            "source": "campaign_test",
            "campaign_id": str(campaign.id),
            "voice_agent_version_id": str(campaign.voice_agent_version_id),
            "test_call": True,
        },
    )

    _audit(
        campaign.organisation,
        actor,
        "campaign.test_call",
        campaign,
        {"attempt_id": str(plan.attempt_id)},
    )

    return plan


async def place_test_call(
    *, organisation_id, campaign_id, phone_number: str, actor
) -> dict[str, Any]:
    phone = normalise_phone(phone_number or "")
    if not phone:
        raise ValidationError(
            "Enter your phone number with its country code, e.g. +2348012345678."
        )

    plan = await _reserve_test_call(
        organisation_id=organisation_id,
        campaign_id=campaign_id,
        phone=phone,
        actor=actor,
    )

    await _dial(plan, now=timezone.now())
    attempt = await DialAttempt.objects.aget(pk=plan.attempt_id)

    return {
        "attempt_id": str(attempt.id),
        "status": attempt.status,
        "phone_number": phone,
        "interaction_id": str(attempt.interaction_id)
        if attempt.interaction_id
        else None,
        "error": attempt.error_message or attempt.error_code or "",
    }
