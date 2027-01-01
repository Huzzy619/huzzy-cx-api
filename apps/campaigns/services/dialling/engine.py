"""Dialling engine: reservation, dial placement, reconciliation, and drain loops."""

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db.models import Q
from django.utils import timezone

from apps.campaigns.models import (
    CallbackRequest,
    CampaignContact,
    DialAttempt,
    OutboundCampaign,
)
from apps.campaigns.services.dialling.common import (
    _adapter_for_connection,
    _setting,
)
from apps.campaigns.services.dialling.eligibility import (
    has_consent_evidence,
    has_live_version,
    is_dialable_phone,
    is_dialling_setup_usable,
    is_number_blocked,
    is_valid_time_zone,
    next_calling_time,
)
from apps.campaigns.services.dialling.lifecycle import complete_campaign
from apps.campaigns.services.dialling.metrics import refresh_campaign_metrics
from apps.campaigns.state import HELD_STATES, OPEN_STATES, S, validate_transition
from apps.common.base_service import BaseService
from apps.common.db import atomic_core
from apps.common.exceptions import InvalidTransitionError
from apps.common.outbox import write_outbox_event
from apps.interactions.models import Interaction
from apps.telephony.services.ingress.events import get_or_create_interaction
from apps.workflows.services.binding.opening_agent import opening_agent_version

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Dialling engine
# ---------------------------------------------------------------------------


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

    version_id = _answering_version_id(campaign, callback_request)
    return _DialPlan(
        attempt_id=attempt.id,
        connection=connection,
        target_number=target_number,
        metadata={
            "attempt_id": str(attempt.id),
            "voice_agent_version_id": str(version_id) if version_id else None,
            "source": "campaign" if campaign else "callback",
            "campaign_id": str(campaign.id) if campaign else None,
            "campaign_contact_id": (
                str(campaign_contact.id) if campaign_contact else None
            ),
            "callback_request_id": (
                str(callback_request.id) if callback_request else None
            ),
            **(metadata or {}),
        },
    )


def _answering_version_id(campaign, callback):
    """The attached workflow's opening agent, else the campaign's own.

    A callback uses the agent it was asked for. ``None`` leaves the call to the
    contact centre's own agent.
    """

    if campaign is None:
        agent = callback.voice_agent if callback else None
        return agent.active_version_id if agent else None

    if campaign.workflow_definition_id:
        opening = opening_agent_version(
            organisation_id=campaign.organisation_id,
            workflow_definition_id=campaign.workflow_definition_id,
        )
        if opening is not None:
            return opening.id

    return campaign.voice_agent_version_id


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

    dialed = await _record_dial_result(
        attempt_id=plan.attempt_id,
        connection=plan.connection,
        target_number=plan.target_number,
        result=result,
        now=now,
    )
    if dialed:
        await _maybe_start_campaign_workflow(attempt_id=plan.attempt_id)

    return dialed


async def _maybe_start_campaign_workflow(*, attempt_id) -> None:
    attempt = await (
        DialAttempt.objects.select_related("campaign", "interaction")
        .filter(pk=attempt_id)
        .afirst()
    )
    if attempt is None or attempt.interaction_id is None or attempt.campaign_id is None:
        return

    campaign = attempt.campaign
    if campaign is None or not campaign.workflow_definition_id:
        return

    from apps.workflows.services.binding.ingress_bind import maybe_start_bound_run

    await maybe_start_bound_run(
        organisation_id=attempt.organisation_id,
        workflow_definition_id=campaign.workflow_definition_id,
        has_simple_agent=bool(campaign.voice_agent_version_id),
        interaction_id=attempt.interaction_id,
        trigger_event="campaign.dial",
        extra_state={
            "channel": "voice",
            "campaign_id": str(campaign.id),
            "attempt_id": str(attempt.id),
            "contact_id": str(attempt.campaign_contact_id or ""),
        },
    )


@atomic_core
def _record_dial_result(
    *, attempt_id, connection, target_number: str, result, now
) -> bool:
    """Save what the provider said when asked to place the call.

    ``accepted`` means ringing, not answered. An unclear answer is stored as
    ``UNKNOWN`` and not dialled again here, because the call may well have gone
    out. An attempt that has already moved on is left alone.
    """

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

        attempt.interaction_id = interaction.id
        attempt.status = S.DIALING
        attempt.save()

        write_outbox_event(
            organisation=attempt.organisation,
            aggregate_type="dial_attempt",
            aggregate_id=attempt.id,
            event_type="dial_attempt.dialing",
            payload={
                "campaign_id": (
                    str(attempt.campaign_id) if attempt.campaign_id else None
                ),
                "callback_request_id": (
                    str(attempt.callback_request_id)
                    if attempt.callback_request_id
                    else None
                ),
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
            "callback_request_id": (
                str(attempt.callback_request_id)
                if attempt.callback_request_id
                else None
            ),
            "interaction_id": (
                str(attempt.interaction_id) if attempt.interaction_id else None
            ),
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
    """Claim a callback for dialling, or return nothing if it should not be called now.

    Checks run from final to temporary: expired and blocked callbacks are closed,
    while calling hours, back-off and the limit on calls at once only delay it. A
    customer who asked to be called is not held to calling hours.
    """

    callback = (
        CallbackRequest.objects.select_related(
            "channel_connection",
            "organisation",
            "contact_centre",
            "interaction",
            "voice_agent__active_version",
        )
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
        _fail_callback(callback, "expired", now)
        return None

    if is_number_blocked(callback.organisation_id, callback.phone_number, now=now):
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

    if callback.voice_agent and not has_live_version(callback.voice_agent):
        # Never let another agent make a call this one was chosen for.
        _fail_callback(callback, "agent_unavailable", now)
        return None

    if not _customer_asked(callback):
        call_at = next_calling_time(now, callback.contact_centre.timezone)
        if call_at > now:
            # Moving the time keeps waiting callbacks out of the queue.
            callback.status = CallbackRequest.Status.SCHEDULED
            callback.preferred_at = call_at
            callback.save(update_fields=["status", "preferred_at", "updated_at"])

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


def _customer_asked(callback: CallbackRequest) -> bool:
    """The number belongs to a conversation, so its customer spoke to us.

    They are called when they asked, at any hour. Any other number waits for
    calling hours, because nothing shows its owner expects a call.
    """

    conversation = callback.interaction
    return conversation is not None and callback.phone_number in (
        conversation.from_number,
        conversation.to_number,
    )


def _fail_callback(callback: CallbackRequest, reason: str, now) -> None:
    callback.status = CallbackRequest.Status.FAILED
    callback.fail_reason = reason
    callback.cancelled_at = now
    callback.save(update_fields=["status", "fail_reason", "cancelled_at", "updated_at"])

    write_outbox_event(
        organisation=callback.organisation,
        aggregate_type="callback_request",
        aggregate_id=callback.id,
        event_type="callback.failed",
        payload={"reason": reason},
    )


async def _drain_campaigns(*, now, budget: int) -> int:
    """Dial contacts from running campaigns until the budget is used.

    Capacity is checked again before every contact, since each call uses some. A
    campaign past its end date is completed here.
    """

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
    """Claim a campaign contact for dialling, or return nothing.

    Everything is checked again under a lock, because the campaign may have been
    paused since the contact was picked. Missing consent closes the contact before
    calling hours are considered; hours only delay it. The attempt is saved before
    any call is placed, so a crash cannot cause a second call.
    """

    contact = CampaignContact.objects.select_for_update().get(pk=contact_id)

    campaign = (
        OutboundCampaign.objects.select_related(
            "organisation",
            "contact_centre",
            "channel_connection",
            "voice_agent",
            "voice_agent_version",
            "workflow_definition",
        )
        .select_for_update(of=("self",))
        .get(pk=campaign_id)
    )
    if campaign.status != OutboundCampaign.Status.RUNNING:
        return None
    if not _in_schedule_window(campaign, now):
        return None
    if contact.status != CampaignContact.Status.PENDING:
        return None
    if contact.next_available_at and contact.next_available_at > now:
        return None

    if DialAttempt.objects.filter(
        campaign_contact=contact, status__in=OPEN_STATES
    ).exists():
        return None

    if not is_dialling_setup_usable(campaign):
        return None
    if not _concurrency_ok(campaign, now) or not _rate_ok(campaign, now):
        return None

    reason = _evidence_block_reason(campaign, contact, now)
    if reason:
        _finish_blocked_contact(campaign, contact, reason, now)
        return None

    if not _in_contact_hours(campaign, now, contact=contact):
        return None

    reason = _dialling_block_reason(campaign, contact, now)
    if reason:
        _finish_blocked_contact(campaign, contact, reason, now)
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


def _evidence_block_reason(campaign, contact: CampaignContact, now) -> str:
    """Why the contact can never be dialled; checked before contact hours."""

    if not has_consent_evidence(
        ref=contact.consent_ref,
        given_at=contact.consent_at,
        purpose=contact.consent_purpose,
        campaign_purpose=campaign.purpose,
        now=now,
    ):
        return "consent_invalid"

    if not is_valid_time_zone(contact.time_zone):
        return "invalid_time_zone"

    return ""


def _dialling_block_reason(campaign, contact: CampaignContact, now) -> str:
    """Why the contact must not be called; checked inside contact hours."""

    if not is_dialable_phone(contact.phone_number):
        return "invalid_phone_number"
    if contact.attempt_count >= campaign.attempt_cap:
        return "attempt_limit_reached"
    if is_number_blocked(campaign.organisation_id, contact.phone_number, now=now):
        return "suppressed"

    return ""


def _finish_blocked_contact(
    campaign, contact: CampaignContact, reason: str, now
) -> None:
    contact.status = CampaignContact.Status.FINISHED
    contact.finished_reason = reason
    fields = ["status", "finished_reason", "updated_at"]

    if reason == "suppressed":
        contact.last_attempt_at = now
        fields.append("last_attempt_at")

    contact.save(update_fields=fields)

    events = {
        "consent_invalid": (
            "campaign_contact.compliance_blocked",
            {"reason": "invalid_consent_evidence"},
        ),
        "suppressed": (
            "campaign_contact.suppressed",
            {"phone_number": contact.phone_number},
        ),
    }

    if reason in events:
        event_type, payload = events[reason]
        write_outbox_event(
            organisation=campaign.organisation,
            aggregate_type="campaign_contact",
            aggregate_id=contact.id,
            event_type=event_type,
            payload=payload,
        )

    _maybe_complete_campaign(campaign, now)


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
        # A call a person wrapped up completes without ever being "ended".
        "interaction.completed",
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
            campaign = attempt.campaign
            if campaign is None:
                contact.save(
                    update_fields=[
                        "status",
                        "last_attempt_at",
                        "next_available_at",
                        "finished_reason",
                    ]
                )
                return

            remaining = campaign.attempt_cap - contact.attempt_count
            if remaining > 0:
                contact.status = CampaignContact.Status.PENDING
                contact.next_available_at = now + timedelta(
                    seconds=campaign.retry_after_seconds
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


def _in_contact_hours(
    campaign: OutboundCampaign, now, *, contact: CampaignContact | None = None
) -> bool:
    zone_name = (
        contact.time_zone if contact is not None else campaign.contact_centre.timezone
    )

    try:
        zone = ZoneInfo(zone_name)
    except ZoneInfoNotFoundError, ValueError:
        return False

    local_now = now.astimezone(zone)
    start = campaign.contact_hours_start
    end = campaign.contact_hours_end
    if end <= start:
        return False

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


class DriveDiallingService(BaseService):
    """Run one dialler pass. Workers call ``drive_dialling`` directly."""

    async def process(self, *args: Any, **kwargs: Any):
        return await drive_dialling()
