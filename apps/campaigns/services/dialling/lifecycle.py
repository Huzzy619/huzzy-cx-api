"""
Campaign lifecycle:
create, preview, approve, schedule, start/pause/resume, complete/cancel.
"""

import logging
from datetime import datetime
from datetime import time as time_type
from typing import Any

from django.utils import timezone

from apps.campaigns.models import OutboundCampaign
from apps.campaigns.services.dialling.common import _audit
from apps.campaigns.services.dialling.eligibility import is_agent_version_usable
from apps.campaigns.services.overview.preview import campaign_preview_data
from apps.common.db import atomic_core
from apps.common.exceptions import ValidationError
from apps.common.outbox import write_outbox_event
from apps.common.tenancy import assert_same_organisation
from apps.contact_centres.models import ChannelConnection
from apps.voice_agents.models import VoiceAgentVersion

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
    """Create a draft campaign after checking that its parts belong together.

    The agent needs a published version, and the agent and voice channel must be in
    the chosen contact centre. The published version is fixed on the campaign.
    """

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
    if not is_agent_version_usable(
        voice_agent, version, statuses={VoiceAgentVersion.Status.PUBLISHED}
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


def _campaign_gate_errors(campaign: OutboundCampaign) -> list[str]:
    preview = campaign_preview_data(campaign)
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

    return await sync_to_async(campaign_preview_data, thread_sensitive=True)(locked)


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
    """Set or move when an approved campaign starts and ends, until it starts."""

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
