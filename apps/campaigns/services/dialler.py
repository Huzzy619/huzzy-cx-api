"""Campaign, callback and agentic outbound dialling services.

Product intent: humans supply an audience list; specialized **AI voice agents**
traverse it and place calls. Each dial creates an outbound ``Interaction``
bound to the campaign's ``VoiceAgent``. Humans supervise and handle escalations
— they are not the default dialer.

Responsibilities:

* campaign lifecycle (draft -> approved -> scheduled -> running -> paused /
  completed / cancelled) with every transition audited and locked,
* audience staging and contact import,
* consent / suppression / contact-hours / rate / concurrency / approval gates,
* the dialling engine: place outbound calls through the telephony adapter for
  the campaign's published voice agent, record a ``DialAttempt`` and outbound
  ``Interaction`` per dial,
* provider-event reconciliation: a DialAttempt only reaches ``connected`` /
  ``failed`` / ``abandoned`` / ``completed`` when a provider event confirms it,
* notifications of opt-outs so the engine stops dialling a number.

The engine never guesses an external outcome. A provider timeout or a dial
that returns no call id is stored as ``unknown`` and blocks the number until a
late event or an operator resolves it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import time as time_type
from datetime import timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db import IntegrityError
from django.db.models import Q
from django.utils import timezone

from apps.audit.models import record_audit_event
from apps.campaigns.models import (
    CallbackRequest,
    CampaignAudience,
    CampaignContact,
    CampaignMetric,
    ContactPreference,
    DialAttempt,
    OutboundCampaign,
    SuppressionEntry,
)
from apps.campaigns.state import (
    HELD_STATES,
    OPEN_STATES,
    S,
    validate_transition,
)
from apps.common.base_service import BaseService
from apps.common.db import atomic_core
from apps.common.exceptions import (
    InvalidTransitionError,
    ValidationError,
)
from apps.common.outbox import write_outbox_event
from apps.common.tenancy import assert_same_organisation
from apps.interactions.models import Interaction
from apps.telephony.services.events import get_or_create_interaction

logger = logging.getLogger(__name__)

_CAMPAIGN_EVENT_TYPES = {
    OutboundCampaign.Status.APPROVED: "campaign.approved",
    OutboundCampaign.Status.SCHEDULED: "campaign.scheduled",
    OutboundCampaign.Status.RUNNING: "campaign.started",
    OutboundCampaign.Status.PAUSED: "campaign.paused",
    OutboundCampaign.Status.COMPLETED: "campaign.completed",
    OutboundCampaign.Status.CANCELLED: "campaign.cancelled",
}

_CALLBACK_EVENT_TYPES = {
    CallbackRequest.Status.COMPLETED: "callback.completed",
    CallbackRequest.Status.FAILED: "callback.failed",
    CallbackRequest.Status.CANCELLED: "callback.cancelled",
}


def _setting(name: str, default: Any) -> Any:
    return getattr(settings, name, default)


def normalise_phone(value: str) -> str:
    """Normalise a phone number to the platform's +E.164-ish shape."""
    clean = "".join(ch for ch in (value or "") if ch.isdigit() or ch == "+")
    if clean and not clean.startswith("+"):
        clean = f"+{clean}"
    return clean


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
    description: str = "",
    scheduled_start=None,
    scheduled_end=None,
    contact_hours_start=None,
    contact_hours_end=None,
    max_calls_per_minute: int = 60,
    max_concurrent_calls: int = 25,
    attempt_cap: int = 3,
    retry_after_seconds: int = 300,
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
    campaign = OutboundCampaign.objects.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        voice_agent=voice_agent,
        name=name,
        description=description,
        scheduled_start=scheduled_start,
        scheduled_end=scheduled_end,
        contact_hours_start=contact_hours_start or time_type(9, 0),
        contact_hours_end=contact_hours_end or time_type(17, 0),
        max_calls_per_minute=max_calls_per_minute,
        max_concurrent_calls=max_concurrent_calls,
        attempt_cap=attempt_cap,
        retry_after_seconds=retry_after_seconds,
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
    errors: list[str] = []
    if not campaign.audiences.filter(status=CampaignAudience.Status.READY).exists():
        errors.append("No ready audience is staged for this campaign.")
    elif not campaign.audiences.filter(
        status=CampaignAudience.Status.READY, total_contacts__gt=0
    ).exists():
        errors.append("The ready audience has no contacts.")
    if not campaign.channel_connection.is_active:
        errors.append("The outbound channel connection is disabled.")
    if (
        not _adapter_for_connection(campaign.channel_connection)
        .capabilities()
        .outbound_calls
    ):  # noqa: E501
        errors.append("The telephony provider does not support outbound calls.")
    if campaign.contact_hours_end <= campaign.contact_hours_start:
        errors.append("contact_hours_end must be later than contact_hours_start.")
    if (
        campaign.scheduled_start
        and campaign.scheduled_end
        and campaign.scheduled_end < campaign.scheduled_start
    ):
        errors.append("scheduled_end must not precede scheduled_start.")
    return errors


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
            "scheduled_start": (
                locked.scheduled_start.isoformat() if locked.scheduled_start else None
            ),
            "scheduled_end": (
                locked.scheduled_end.isoformat() if locked.scheduled_end else None
            ),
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
        payload={"run_finished_at": locked.run_finished_at.isoformat()},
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


# ---------------------------------------------------------------------------
# Audience staging
# ---------------------------------------------------------------------------


@atomic_core
def import_campaign_audience(
    *,
    campaign: OutboundCampaign,
    name: str,
    contacts: list[dict[str, Any]],
    source_reference: str = "",
    actor=None,
) -> CampaignAudience:
    locked = OutboundCampaign.objects.select_for_update().get(pk=campaign.pk)
    if locked.status in {
        OutboundCampaign.Status.RUNNING,
        OutboundCampaign.Status.SCHEDULED,
        OutboundCampaign.Status.COMPLETED,
        OutboundCampaign.Status.CANCELLED,
    }:
        raise ValidationError(
            "Contacts can only be staged while the campaign is draft or approved.",
            current_status=locked.status,
        )

    existing_phones = set(locked.contacts.values_list("phone_number", flat=True))
    seen: set[str] = set()
    rows: list[dict] = []
    invalid = 0
    for entry in contacts:
        phone = normalise_phone(entry.get("phone_number"))
        if not phone or phone == "+" or phone in seen or phone in existing_phones:
            invalid += 1
            continue
        seen.add(phone)
        rows.append(
            {
                "phone_number": phone,
                "priority": int(entry.get("priority", 100) or 100),
            }
        )

    audience = CampaignAudience.objects.create(
        organisation=locked.organisation,
        campaign=locked,
        name=name,
        status=CampaignAudience.Status.READY,
        source_reference=source_reference,
        total_contacts=len(rows),
        invalid_contacts=invalid,
    )

    try:
        CampaignContact.objects.bulk_create(
            [
                CampaignContact(
                    organisation=locked.organisation,
                    campaign=locked,
                    audience=audience,
                    phone_number=row["phone_number"],
                    priority=row["priority"],
                )
                for row in rows
            ],
            batch_size=500,
        )
    except IntegrityError:
        # Bulk create has no per-row conflict handling; a race with another
        # import would violate the unique constraint. Re-read the rejection.
        # In practice imports of one campaign are serialised by the row lock.
        invalid += locked.contacts.filter(phone_number__in=seen).count()
        audience.total_contacts = len(rows) - invalid
        audience.invalid_contacts = invalid
        audience.save(
            update_fields=["total_contacts", "invalid_contacts", "updated_at"]
        )
        raise

    write_outbox_event(
        organisation=locked.organisation,
        aggregate_type="campaign",
        aggregate_id=locked.id,
        event_type="campaign.audience_loaded",
        payload={"audience_id": str(audience.id), "contacts": len(rows)},
    )
    _audit(
        locked.organisation,
        actor,
        "campaign.audience_loaded",
        locked,
        {"audience_id": str(audience.id), "contacts": len(rows), "invalid": invalid},
    )
    return audience


# ---------------------------------------------------------------------------
# Consent and suppression
# ---------------------------------------------------------------------------


def _number_is_suppressed(organisation_id, phone_number: str, now=None) -> bool:
    now = now or timezone.now()
    if ContactPreference.objects.filter(
        organisation_id=organisation_id,
        phone_number=phone_number,
        allow_calls=False,
    ).exists():
        return True
    return (
        SuppressionEntry.objects.filter(
            organisation_id=organisation_id,
            phone_number=phone_number,
            is_active=True,
        )
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        .exists()
    )


@atomic_core
def register_opt_out(
    *,
    organisation,
    phone_number: str,
    reason: str = "customer_request",
    source: str = "api",
    actor=None,
) -> ContactPreference:
    """Record a durable opt-out and stop the dialling engine for that number.

    Pending campaign contacts and callback requests for the number are
    finished/cancelled; an in-flight call is allowed to complete but will not
    be redialled.
    """
    phone = normalise_phone(phone_number)
    preference, _ = ContactPreference.objects.get_or_create(
        organisation=organisation,
        phone_number=phone,
        defaults={"allow_calls": True},
    )
    preference.allow_calls = False
    preference.opt_out_reason = reason
    preference.opt_out_source = source
    preference.opt_out_at = timezone.now()
    preference.save(
        update_fields=[
            "allow_calls",
            "opt_out_reason",
            "opt_out_source",
            "opt_out_at",
            "updated_at",
        ]
    )

    CampaignContact.objects.filter(
        organisation=organisation,
        phone_number=phone,
        status__in=[
            CampaignContact.Status.PENDING,
            CampaignContact.Status.DIALING,
        ],
    ).update(
        status=CampaignContact.Status.FINISHED,
        finished_reason="opted_out",
        updated_at=timezone.now(),
    )
    CallbackRequest.objects.filter(
        organisation=organisation,
        phone_number=phone,
        status__in=[
            CallbackRequest.Status.REQUESTED,
            CallbackRequest.Status.SCHEDULED,
        ],
    ).update(
        status=CallbackRequest.Status.CANCELLED,
        cancel_reason="opted_out",
        cancelled_at=timezone.now(),
        updated_at=timezone.now(),
    )

    write_outbox_event(
        organisation=organisation,
        aggregate_type="contact_preference",
        aggregate_id=preference.id,
        event_type="contact.opted_out",
        payload={"phone_number": phone, "reason": reason, "source": source},
    )
    _audit(
        organisation,
        actor,
        "contact.opted_out",
        preference,
        {"phone_number": phone, "reason": reason, "source": source},
        resource_type="contact_preference",
    )
    return preference


@atomic_core
def add_suppression(
    *,
    organisation,
    phone_number: str,
    reason: str = "",
    source: str = "api",
    expires_at=None,
    actor=None,
) -> SuppressionEntry:
    phone = normalise_phone(phone_number)
    entry, created = SuppressionEntry.objects.get_or_create(
        organisation=organisation,
        phone_number=phone,
        defaults={
            "reason": reason,
            "source": source,
            "expires_at": expires_at,
            "is_active": True,
        },
    )
    if not created:
        if expires_at is not None:
            entry.expires_at = expires_at
        if reason:
            entry.reason = reason
        entry.source = source
        entry.is_active = True
        entry.save(
            update_fields=[
                "reason",
                "source",
                "expires_at",
                "is_active",
                "updated_at",
            ]
        )
    write_outbox_event(
        organisation=organisation,
        aggregate_type="suppression_entry",
        aggregate_id=entry.id,
        event_type="suppression.added",
        payload={"phone_number": phone, "reason": reason},
    )
    _audit(
        organisation,
        actor,
        "suppression.added",
        entry,
        {"phone_number": phone, "reason": reason},
        resource_type="suppression_entry",
    )
    return entry


@atomic_core
def lift_suppression(*, organisation, phone_number: str, actor=None) -> bool:
    phone = normalise_phone(phone_number)
    updated = SuppressionEntry.objects.filter(
        organisation=organisation, phone_number=phone, is_active=True
    ).update(is_active=False, updated_at=timezone.now())
    if updated:
        _audit(
            organisation,
            actor,
            "suppression.lifted",
            None,
            {"phone_number": phone},
            resource_type="suppression_entry",
        )
    return updated > 0


# ---------------------------------------------------------------------------
# Callback requests
# ---------------------------------------------------------------------------


@atomic_core
def create_callback_request(
    *,
    organisation,
    channel_connection,
    phone_number: str,
    contact_centre=None,
    queue=None,
    voice_agent=None,
    interaction=None,
    callback_reason: str = "",
    preferred_at=None,
    expires_at=None,
    requested_by=None,
    actor=None,
) -> CallbackRequest:
    contact_centre = contact_centre or channel_connection.contact_centre
    assert_same_organisation(
        organisation=organisation,
        objects=[
            ("contact_centre", contact_centre),
            ("channel_connection", channel_connection),
            ("queue", queue),
            ("voice_agent", voice_agent),
            ("interaction", interaction),
        ],
    )
    phone = normalise_phone(phone_number)
    if not phone or phone == "+":
        raise ValidationError("A valid phone number is required.")
    callback = CallbackRequest.objects.create(
        organisation=organisation,
        interaction=interaction,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        queue=queue,
        voice_agent=voice_agent,
        phone_number=phone,
        callback_reason=callback_reason,
        status=(
            CallbackRequest.Status.SCHEDULED
            if preferred_at and preferred_at > timezone.now()
            else CallbackRequest.Status.REQUESTED
        ),
        preferred_at=preferred_at,
        expires_at=expires_at,
        requested_by=requested_by,
    )
    write_outbox_event(
        organisation=organisation,
        aggregate_type="callback_request",
        aggregate_id=callback.id,
        event_type="callback.requested",
        payload={
            "phone_number": phone,
            "preferred_at": preferred_at.isoformat() if preferred_at else None,
        },
    )
    _audit(
        organisation,
        actor or requested_by,
        "callback.requested",
        callback,
        {"phone_number": phone},
        resource_type="callback_request",
    )
    return callback


@atomic_core
def cancel_callback(
    *, callback: CallbackRequest, reason: str = "", actor=None
) -> CallbackRequest:
    locked = CallbackRequest.objects.select_for_update().get(pk=callback.pk)
    if locked.status in {
        CallbackRequest.Status.COMPLETED,
        CallbackRequest.Status.CANCELLED,
    }:
        return locked
    locked.status = CallbackRequest.Status.CANCELLED
    locked.cancelled_at = timezone.now()
    locked.cancel_reason = reason
    locked.save(update_fields=["status", "cancelled_at", "cancel_reason", "updated_at"])
    write_outbox_event(
        organisation=locked.organisation,
        aggregate_type="callback_request",
        aggregate_id=locked.id,
        event_type="callback.cancelled",
        payload={"reason": reason},
    )
    _audit(
        locked.organisation,
        actor,
        "callback.cancelled",
        locked,
        {"reason": reason},
        resource_type="callback_request",
    )
    return locked


# ---------------------------------------------------------------------------
# Dialling engine
# ---------------------------------------------------------------------------


def _adapter_for_connection(connection):
    from apps.telephony.registry import get_telephony_adapter

    slug = getattr(connection, "provider", "") or settings.TELEPHONY_PROVIDER
    return get_telephony_adapter(slug)


@dataclass(frozen=True)
class _DialPlan:
    attempt_id: UUID
    connection: Any
    target_number: str
    metadata: dict


def _reserve_attempt(
    *,
    organisation,
    connection,
    target_number: str,
    campaign=None,
    campaign_contact=None,
    callback_request=None,
    attempt_number: int = 1,
    metadata: dict | None = None,
) -> _DialPlan:
    """Stage a ``requested`` attempt so the number is held while the provider
    is asked; the outcome is recorded by ``_record_dial_result``."""
    attempt = DialAttempt.objects.create(
        organisation=organisation,
        campaign=campaign,
        campaign_contact=campaign_contact,
        callback_request=callback_request,
        attempt_number=attempt_number,
        status=S.REQUESTED,
    )
    return _DialPlan(
        attempt_id=attempt.id,
        connection=connection,
        target_number=target_number,
        metadata={
            "source": "campaign" if campaign else "callback",
            "campaign_id": str(campaign.id) if campaign else None,
            "campaign_contact_id": (
                str(campaign_contact.id) if campaign_contact else None
            ),
            "callback_request_id": str(callback_request.id)
            if callback_request
            else None,
            **(metadata or {}),
        },
    )


async def _dial(plan: _DialPlan, *, now) -> bool:
    """Ask the provider to dial outside any transaction, then record it.

    ``accepted`` moves the attempt to ``dialing``; ``rejected`` is a known
    failure; anything else is ``unknown`` and must be reconciled before the
    number is redialled.
    """
    adapter = _adapter_for_connection(plan.connection)
    result = await adapter.place_call(
        connection=plan.connection,
        target_number=plan.target_number,
        metadata=plan.metadata,
    )
    return await _record_dial_result(
        attempt_id=plan.attempt_id,
        connection=plan.connection,
        target_number=plan.target_number,
        result=result,
        now=now,
    )


@atomic_core
def _record_dial_result(
    *, attempt_id, connection, target_number: str, result, now
) -> bool:
    attempt = (
        DialAttempt.objects.select_for_update(of=("self",))
        .select_related("organisation", "campaign")
        .get(pk=attempt_id)
    )
    if attempt.status != S.REQUESTED:
        # Stale reconciliation already resolved the attempt.
        return False

    callback = None
    if attempt.callback_request_id:
        callback = CallbackRequest.objects.select_for_update().get(
            pk=attempt.callback_request_id
        )
        attempt.callback_request = callback
    if attempt.campaign_contact_id:
        attempt.campaign_contact = CampaignContact.objects.select_for_update().get(
            pk=attempt.campaign_contact_id
        )

    attempt.provider_call_id = result.provider_call_id or ""
    if result.status == "accepted":
        interaction, _ = get_or_create_interaction(
            connection=connection,
            provider_call_id=result.provider_call_id,
            from_number=connection.inbound_number,
            to_number=target_number,
            direction=Interaction.Direction.OUTBOUND,
            causation_id=f"dial:{str(attempt.id)}",
        )
        attempt.interaction = interaction
        attempt.status = S.DIALING
        attempt.save()
        write_outbox_event(
            organisation=attempt.organisation,
            aggregate_type="dial_attempt",
            aggregate_id=attempt.id,
            event_type="dial_attempt.dialing",
            payload={
                "campaign_id": str(attempt.campaign_id)
                if attempt.campaign_id
                else None,
                "callback_request_id": str(attempt.callback_request_id)
                if attempt.callback_request_id
                else None,
                "interaction_id": str(interaction.id),
                "provider_call_id": result.provider_call_id,
            },
            correlation_id=getattr(interaction, "correlation_id", None),
        )
    elif result.status == "rejected":
        attempt.status = S.FAILED
        attempt.error_code = result.error_code or "provider_rejected"
        attempt.error_message = result.error_message or ""
        attempt.ended_at = now
        attempt.save()
        _write_dial_outbox(attempt, "dial_attempt.failed")
    else:
        attempt.status = S.UNKNOWN
        attempt.error_code = result.error_code or "ambiguous_outcome"
        attempt.error_message = (
            result.error_message
            or "Provider outcome is ambiguous; the attempt must be reconciled."
        )
        attempt.reconciled_at = now
        attempt.ended_at = now
        attempt.save()
        _write_dial_outbox(attempt, "dial_attempt.unknown")

    if callback is not None and attempt.status == S.DIALING:
        callback.status = CallbackRequest.Status.DIALING
        callback.save(update_fields=["status", "updated_at"])
    _apply_attempt_outcome(attempt, now)
    return attempt.status == S.DIALING


def _write_dial_outbox(attempt: DialAttempt, event_type: str) -> None:
    write_outbox_event(
        organisation=attempt.organisation,
        aggregate_type="dial_attempt",
        aggregate_id=attempt.id,
        event_type=event_type,
        payload={
            "campaign_id": str(attempt.campaign_id) if attempt.campaign_id else None,
            "callback_request_id": str(attempt.callback_request_id)
            if attempt.callback_request_id
            else None,
            "interaction_id": str(attempt.interaction_id)
            if attempt.interaction_id
            else None,
            "provider_call_id": attempt.provider_call_id,
            "error_code": attempt.error_code,
        },
    )


@dataclass(frozen=True)
class DriveSummary:
    stale_reconciled: int = 0
    callbacks_dialed: int = 0
    campaign_dials: int = 0
    campaigns_completed: int = 0


async def drive_dialling(*, batch_size: int | None = None) -> DriveSummary:
    """Idempotent tick: reconcile staleness, dial callbacks, then campaigns.

    Safe to run on a beat schedule; every operation is row-locked and every
    re-entry re-checks the same gates.
    """
    budget = batch_size or int(_setting("CAMPAIGN_DRIVE_BATCH_SIZE", 100))
    now = timezone.now()

    stale = await _reconcile_stale_dials(now=now)
    callback_budget = max(budget // 5, 5)
    callbacks_dialed = await _drain_callbacks(now=now, budget=callback_budget)
    dialed = await _drain_campaigns(now=now, budget=budget - callback_budget)
    if dialed > 0:
        callbacks_dialed += await _drain_callbacks(now=now, budget=1)
    completed = await _finalise_campaigns(now=now)

    return DriveSummary(
        stale_reconciled=stale,
        callbacks_dialed=callbacks_dialed,
        campaign_dials=dialed,
        campaigns_completed=completed,
    )


@atomic_core
def _reconcile_stale_dials(*, now, batch_size: int = 200) -> int:
    timeout = int(_setting("CAMPAIGN_DIAL_TIMEOUT_SECONDS", 120))
    if timeout <= 0:
        return 0
    cutoff = now - timedelta(seconds=timeout)
    attempts = list(
        DialAttempt.objects.select_for_update(skip_locked=True)
        .filter(status__in=[S.REQUESTED, S.DIALING], updated_at__lte=cutoff)
        .order_by("updated_at")[:batch_size]
    )
    for attempt in attempts:
        _move_attempt(
            attempt,
            S.UNKNOWN,
            now=now,
            error_code="provider_timeout",
            error_message="No provider outcome within the dial timeout.",
        )
        _apply_attempt_outcome(attempt, now)
    return len(attempts)


async def _drain_callbacks(*, now, budget: int) -> int:
    dialed = 0
    candidates = (
        CallbackRequest.objects.filter(
            status__in=[
                CallbackRequest.Status.REQUESTED,
                CallbackRequest.Status.SCHEDULED,
            ]
        )
        .filter(Q(preferred_at__isnull=True) | Q(preferred_at__lte=now))
        .order_by("-created_at")
        .values_list("id", flat=True)[: budget * 4]
    )
    callback_ids = [callback_id async for callback_id in candidates]
    for callback_id in callback_ids:
        if dialed >= budget:
            break
        plan = await _reserve_callback_dial(callback_id=callback_id, now=now)
        if plan is not None and await _dial(plan, now=now):
            dialed += 1
    return dialed


@atomic_core
def _reserve_callback_dial(*, callback_id, now) -> _DialPlan | None:
    callback = (
        CallbackRequest.objects.select_related("channel_connection", "organisation")
        .select_for_update(of=("self",))
        .get(pk=callback_id)
    )
    if callback.status not in {
        CallbackRequest.Status.REQUESTED,
        CallbackRequest.Status.SCHEDULED,
    }:
        return None
    if callback.status == CallbackRequest.Status.SCHEDULED:
        if callback.preferred_at is not None and callback.preferred_at > now:
            return None
    if callback.expires_at and callback.expires_at <= now:
        callback.status = CallbackRequest.Status.FAILED
        callback.fail_reason = "expired"
        callback.cancelled_at = now
        callback.save(
            update_fields=["status", "fail_reason", "cancelled_at", "updated_at"]
        )
        write_outbox_event(
            organisation=callback.organisation,
            aggregate_type="callback_request",
            aggregate_id=callback.id,
            event_type="callback.failed",
            payload={"reason": "expired"},
        )
        return None
    if _number_is_suppressed(callback.organisation_id, callback.phone_number, now):
        callback.status = CallbackRequest.Status.CANCELLED
        callback.cancel_reason = "suppressed"
        callback.cancelled_at = now
        callback.save(
            update_fields=["status", "cancel_reason", "cancelled_at", "updated_at"]
        )
        write_outbox_event(
            organisation=callback.organisation,
            aggregate_type="callback_request",
            aggregate_id=callback.id,
            event_type="callback.cancelled",
            payload={"reason": "suppressed"},
        )
        return None

    backoff = int(_setting("CALLBACK_RETRY_AFTER_SECONDS", 60))
    if callback.last_attempt_at and (
        (now - callback.last_attempt_at).total_seconds() < backoff
    ):
        return None
    if DialAttempt.objects.filter(
        callback_request=callback, status__in=OPEN_STATES
    ).exists():
        return None
    held = DialAttempt.objects.filter(status__in=HELD_STATES).count()
    if held >= int(_setting("CALLBACK_MAX_CONCURRENT_CALLS", 25)):
        return None

    plan = _reserve_attempt(
        organisation=callback.organisation,
        connection=callback.channel_connection,
        target_number=callback.phone_number,
        callback_request=callback,
        attempt_number=callback.attempt_count + 1,
        metadata={"source": "callback", "callback_id": str(callback.id)},
    )
    callback.attempt_count += 1
    callback.last_attempt_at = now
    callback.save(update_fields=["attempt_count", "last_attempt_at", "updated_at"])
    return plan


async def _drain_campaigns(*, now, budget: int) -> int:
    dialed = 0
    campaigns = [
        campaign
        async for campaign in OutboundCampaign.objects.select_related(
            "contact_centre", "channel_connection"
        )
        .filter(status=OutboundCampaign.Status.RUNNING)
        .order_by("run_started_at")
    ]
    for campaign in campaigns:
        if dialed >= budget:
            break
        if not _in_schedule_window(campaign, now):
            if campaign.scheduled_end and now >= campaign.scheduled_end:
                await complete_campaign(campaign=campaign, actor=None)
            continue
        if not _in_contact_hours(campaign, now):
            continue
        if not await _has_dial_capacity(campaign, now):
            continue
        contacts = (
            CampaignContact.objects.filter(
                campaign=campaign, status=CampaignContact.Status.PENDING
            )
            .filter(Q(next_available_at__isnull=True) | Q(next_available_at__lte=now))
            .order_by("priority", "created_at")
            .values_list("id", flat=True)[: budget - dialed + 1]
        )
        contact_ids = [contact_id async for contact_id in contacts]
        for contact_id in contact_ids:
            if dialed >= budget:
                break
            if not await _has_dial_capacity(campaign, now):
                break
            plan = await _reserve_contact_dial(
                campaign_id=campaign.id, contact_id=contact_id, now=now
            )
            if plan is not None and await _dial(plan, now=now):
                dialed += 1
        await _settle_campaign(campaign_id=campaign.id, now=now)
    return dialed


@atomic_core
def _reserve_contact_dial(*, campaign_id, contact_id, now) -> _DialPlan | None:
    contact = CampaignContact.objects.select_for_update().get(pk=contact_id)
    campaign = (
        OutboundCampaign.objects.select_related(
            "organisation", "contact_centre", "channel_connection"
        )
        .select_for_update(of=("self",))
        .get(pk=campaign_id)
    )
    if campaign.status != OutboundCampaign.Status.RUNNING:
        return None
    if not _in_schedule_window(campaign, now) or not _in_contact_hours(campaign, now):
        return None
    if contact.status != CampaignContact.Status.PENDING:
        return None
    if contact.next_available_at and contact.next_available_at > now:
        return None
    if DialAttempt.objects.filter(
        campaign_contact=contact, status__in=OPEN_STATES
    ).exists():
        return None
    if not _concurrency_ok(campaign, now) or not _rate_ok(campaign, now):
        return None

    if _number_is_suppressed(campaign.organisation_id, contact.phone_number, now):
        contact.status = CampaignContact.Status.FINISHED
        contact.finished_reason = "suppressed"
        contact.last_attempt_at = now
        contact.save(
            update_fields=[
                "status",
                "finished_reason",
                "last_attempt_at",
                "updated_at",
            ]
        )
        write_outbox_event(
            organisation=campaign.organisation,
            aggregate_type="campaign_contact",
            aggregate_id=contact.id,
            event_type="campaign_contact.suppressed",
            payload={"phone_number": contact.phone_number},
        )
        _maybe_complete_campaign(campaign, now)
        return None

    plan = _reserve_attempt(
        organisation=campaign.organisation,
        connection=campaign.channel_connection,
        target_number=contact.phone_number,
        campaign=campaign,
        campaign_contact=contact,
        attempt_number=contact.attempt_count + 1,
        metadata={"source": "campaign", "campaign_contact_id": str(contact.id)},
    )
    contact.attempt_count += 1
    contact.last_attempt_at = now
    contact.save(update_fields=["attempt_count", "last_attempt_at", "updated_at"])
    return plan


@atomic_core
def reconcile_dial_for_interaction(*, interaction_id, event_type: str) -> list[str]:
    """Advance open dial attempts from a canonical interaction event.

    Only ``connected``, ``failed``, ``abandoned`` and ``completed`` are ever
    reached through reconciliation, which is what ties the DialAttempt status
    machine to real provider outcomes.
    """
    interaction = Interaction.objects.select_for_update().get(pk=interaction_id)
    if event_type not in {
        "interaction.answered",
        "interaction.ended",
        "interaction.failed",
    }:
        return []

    attempts = list(
        DialAttempt.objects.select_for_update().filter(
            interaction=interaction, status__in=OPEN_STATES
        )
    )
    now = timezone.now()
    for attempt in attempts:
        if event_type == "interaction.answered":
            target = S.CONNECTED
        elif event_type == "interaction.failed":
            target = S.FAILED
        elif interaction.answered_at is not None:
            target = S.COMPLETED
        else:
            target = S.ABANDONED
        _move_attempt(attempt, target, now=now)
        _apply_attempt_outcome(attempt, now)
    return [str(attempt.id) for attempt in attempts]


def _move_attempt(
    attempt: DialAttempt,
    target: str,
    *,
    now,
    error_code: str = "",
    error_message: str = "",
) -> None:
    try:
        validate_transition(current_status=attempt.status, target_status=target)
    except InvalidTransitionError:
        return
    if attempt.status == target:
        return
    update_fields = ["status", "updated_at"]
    if target == S.CONNECTED:
        attempt.connected_at = now
        update_fields.append("connected_at")
    if target in {S.COMPLETED, S.FAILED, S.ABANDONED, S.UNKNOWN, S.CANCELLED}:
        attempt.ended_at = now
        update_fields.append("ended_at")
    if target in {S.CONNECTED, S.COMPLETED, S.FAILED, S.ABANDONED, S.CANCELLED}:
        attempt.reconciled_at = now
        update_fields.append("reconciled_at")
    if error_code:
        attempt.error_code = error_code
        attempt.error_message = error_message
        update_fields.extend(["error_code", "error_message"])
    attempt.status = target
    attempt.save(update_fields=update_fields)
    _write_dial_outbox(attempt, f"dial_attempt.{target}")


def _apply_attempt_outcome(attempt: DialAttempt, now) -> None:
    """Update the owning contact/callback and metrics after an attempt moves."""
    contact = attempt.campaign_contact
    if contact is not None:
        contact.last_attempt_at = now
        if attempt.status in {S.CONNECTED, S.COMPLETED}:
            contact.status = CampaignContact.Status.FINISHED
            contact.finished_reason = "answered"
        elif attempt.status in {S.FAILED, S.ABANDONED}:
            remaining = attempt.campaign.attempt_cap - contact.attempt_count
            if remaining > 0:
                contact.status = CampaignContact.Status.PENDING
                contact.next_available_at = now + timedelta(
                    seconds=attempt.campaign.retry_after_seconds
                )
            else:
                contact.status = CampaignContact.Status.FINISHED
                contact.finished_reason = "attempts_exhausted"
        elif attempt.status == S.UNKNOWN:
            # Ambiguous: reset to pending but the open attempt blocks redial
            # until the outcome is reconciled.
            contact.status = CampaignContact.Status.PENDING
            contact.next_available_at = now
        contact.save(
            update_fields=[
                "status",
                "last_attempt_at",
                "next_available_at",
                "finished_reason",
                "updated_at",
            ]
        )
        if attempt.campaign is not None:
            _maybe_complete_campaign(attempt.campaign, now)

    callback = attempt.callback_request
    if callback is not None:
        callback.last_attempt_at = now
        if attempt.status == S.COMPLETED:
            callback.status = CallbackRequest.Status.COMPLETED
            callback.completed_at = now
            _write_callback_outbox(callback, "callback.completed")
        elif attempt.status in {S.FAILED, S.ABANDONED}:
            remaining = (
                int(_setting("CALLBACK_MAX_ATTEMPTS", 3)) - callback.attempt_count
            )
            if remaining > 0:
                callback.status = CallbackRequest.Status.REQUESTED
            else:
                callback.status = CallbackRequest.Status.FAILED
                callback.fail_reason = "attempts_exhausted"
                _write_callback_outbox(callback, "callback.failed")
        callback.save(
            update_fields=[
                "status",
                "last_attempt_at",
                "completed_at",
                "fail_reason",
                "updated_at",
            ]
        )

    if attempt.campaign is not None:
        refresh_campaign_metrics(attempt.campaign)


def _write_callback_outbox(callback: CallbackRequest, event_type: str) -> None:
    write_outbox_event(
        organisation=callback.organisation,
        aggregate_type="callback_request",
        aggregate_id=callback.id,
        event_type=event_type,
        payload={"phone_number": callback.phone_number},
    )


def _in_schedule_window(campaign: OutboundCampaign, now) -> bool:
    if campaign.scheduled_start and now < campaign.scheduled_start:
        return False
    if campaign.scheduled_end and now >= campaign.scheduled_end:
        return False
    return True


def _in_contact_hours(campaign: OutboundCampaign, now) -> bool:
    try:
        zone = ZoneInfo(campaign.contact_centre.timezone or "UTC")
    except ZoneInfoNotFoundError:
        zone = ZoneInfo("UTC")
    local_now = now.astimezone(zone)
    start = campaign.contact_hours_start
    end = campaign.contact_hours_end
    if end <= start:
        return True  # defensive; approval validates ordering
    return start <= local_now.time() < end


def _held_attempts(campaign: OutboundCampaign):
    return DialAttempt.objects.filter(campaign=campaign, status__in=HELD_STATES)


def _recent_attempts(campaign: OutboundCampaign, now):
    return DialAttempt.objects.filter(
        campaign=campaign, created_at__gte=now - timedelta(seconds=60)
    )


def _concurrency_ok(campaign: OutboundCampaign, now) -> bool:
    return _held_attempts(campaign).count() < campaign.max_concurrent_calls


def _rate_ok(campaign: OutboundCampaign, now) -> bool:
    return _recent_attempts(campaign, now).count() < campaign.max_calls_per_minute


async def _has_dial_capacity(campaign: OutboundCampaign, now) -> bool:
    if await _held_attempts(campaign).acount() >= campaign.max_concurrent_calls:
        return False
    recent = await _recent_attempts(campaign, now).acount()
    return recent < campaign.max_calls_per_minute


async def _finalise_campaigns(*, now) -> int:
    running = OutboundCampaign.objects.filter(
        status=OutboundCampaign.Status.RUNNING
    ).values_list("id", flat=True)
    campaign_ids = [campaign_id async for campaign_id in running]
    completed = 0
    for campaign_id in campaign_ids:
        if await _settle_campaign(campaign_id=campaign_id, now=now):
            completed += 1
    return completed


@atomic_core
def _settle_campaign(*, campaign_id, now) -> bool:
    campaign = OutboundCampaign.objects.get(pk=campaign_id)
    return _maybe_complete_campaign(campaign, now)


def _maybe_complete_campaign(campaign: OutboundCampaign, now) -> bool:
    if campaign.status != OutboundCampaign.Status.RUNNING:
        return False
    if campaign.scheduled_end and now >= campaign.scheduled_end:
        complete_campaign.sync(campaign=campaign, actor=None)
        return True
    has_pending = CampaignContact.objects.filter(
        campaign=campaign,
        status__in=[
            CampaignContact.Status.PENDING,
            CampaignContact.Status.DIALING,
        ],
    ).exists()
    has_open = DialAttempt.objects.filter(
        campaign=campaign, status__in=OPEN_STATES
    ).exists()
    if has_pending or has_open:
        return False
    complete_campaign.sync(campaign=campaign, actor=None)
    return True


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


def refresh_campaign_metrics(campaign: OutboundCampaign) -> CampaignMetric:
    today = timezone.localdate()
    metric, _ = CampaignMetric.objects.get_or_create(
        campaign=campaign,
        period_start=today,
        defaults={"organisation": campaign.organisation},
    )
    attempts = DialAttempt.objects.filter(campaign=campaign)
    metric.dialed_count = attempts.count()
    metric.connected_count = attempts.filter(
        status__in=[S.CONNECTED, S.COMPLETED]
    ).count()
    metric.completed_count = attempts.filter(status=S.COMPLETED).count()
    metric.abandoned_count = attempts.filter(status=S.ABANDONED).count()
    metric.failed_count = attempts.filter(status=S.FAILED).count()
    metric.unknown_count = attempts.filter(status=S.UNKNOWN).count()
    metric.opted_out_count = campaign.contacts.filter(
        finished_reason="opted_out"
    ).count()
    metric.period_end = today
    metric.save()
    return metric


@atomic_core
def campaign_metric(campaign: OutboundCampaign) -> CampaignMetric:
    return refresh_campaign_metrics(campaign)


def _audit(
    organisation,
    actor,
    action: str,
    resource,
    metadata: dict | None = None,
    resource_type: str = "campaign",
) -> None:
    actor_type = "user" if actor is not None else "system"
    actor_id = ""
    if actor is not None:
        actor_id = str(
            getattr(actor, "user_id", None) or getattr(actor, "id", "") or ""
        )
    record_audit_event(
        organisation=organisation,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        resource_type=resource_type,
        resource_id=str(getattr(resource, "id", "")) if resource else "",
        metadata=metadata or {},
    )


class DriveDiallingService(BaseService):
    """Run one dialler pass. Workers call ``drive_dialling`` directly."""

    async def process(self, *args: Any, **kwargs: Any):
        return await drive_dialling()
