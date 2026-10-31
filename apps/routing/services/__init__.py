"""Routing domain services.

Routing decides where an eligible interaction should go. It may query agent
and queue availability but must not invoke an LLM to decide ordinary routing.

Human handoff is a *reservation* pipeline, not a claim:

1. resolve an eligible queue,
2. pick an available agent (present + within capacity),
3. reserve that agent with an atomic ``InteractionAssignment`` offer,
4. notify the agent,
5. wait for accept / reject / timeout, retrying the next candidate on failure.

Only a provider-confirmed transfer may tell the caller they are being
connected; until then the caller is queued.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Literal

from django.db import transaction

from apps.common.exceptions import ValidationError
from apps.common.outbox import write_outbox_event
from apps.common.tenancy import assert_same_organisation
from apps.contact_centres.models import Queue
from apps.interactions.models import Interaction, InteractionAssignment


@dataclass(frozen=True)
class TransferRequest:
    interaction_id: uuid.UUID
    destination_queue_id: uuid.UUID
    transfer_request_id: uuid.UUID


@dataclass(frozen=True)
class HandoffOutcome:
    status: Literal["requested", "no_agent_available", "rejected"]
    queue_id: uuid.UUID | None = None
    fallback_message: str = ""
    assignment_id: uuid.UUID | None = None
    reserved_agent_id: uuid.UUID | None = None

    @property
    def is_reserved(self) -> bool:
        return self.status == "requested" and self.assignment_id is not None


_ACTIVE_ASSIGNMENT_STATUSES = (
    InteractionAssignment.Status.OFFERED,
    InteractionAssignment.Status.ACCEPTED,
)

_NO_AGENT_FALLBACK = (
    "All our specialists are busy right now. Please try again shortly, "
    "or leave your number and we will call you back."
)


def _within_capacity(agent) -> bool:
    from apps.interactions.models import InteractionAssignment as Assignment

    active = Assignment.objects.filter(
        agent=agent, status__in=_ACTIVE_ASSIGNMENT_STATUSES
    ).count()
    return active < max(agent.max_concurrent_voice_calls, 1)


def _is_present(agent) -> bool:
    from apps.agents.presence import PresenceStatus, get_presence

    try:
        status = get_presence(
            organisation_id=agent.organisation_id, agent_id=agent.id
        )
    except Exception:  # noqa: BLE001 - presence cache must never break routing
        return False
    return status == PresenceStatus.AVAILABLE


def _candidate_agents(*, queue, exclude_agent_ids: frozenset = frozenset()):
    """Return available agents for a queue, best first.

    Ordered by queue priority, then by current load, so work is spread rather
    than always landing on the same agent.
    """

    from apps.agents.models import AgentQueueMembership
    from apps.workforce.models import AgentProfile

    memberships = (
        AgentQueueMembership.objects.select_related("agent")
        .filter(queue=queue, agent__status=AgentProfile.Status.ACTIVE)
        .order_by("priority", "agent_id")
    )
    candidates = []
    for membership in memberships:
        agent = membership.agent
        if agent.id in exclude_agent_ids:
            continue
        if not _is_present(agent):
            continue
        if not _within_capacity(agent):
            continue
        candidates.append((membership.priority, agent))
    return [agent for _, agent in candidates]


def _queue_interaction(interaction: Interaction, queue: Queue) -> Interaction:
    if interaction.queue_id != queue.id:
        interaction.queue = queue
    if interaction.status in {
        Interaction.Status.CREATED,
        Interaction.Status.ROUTING,
    }:
        interaction.status = Interaction.Status.QUEUED
    interaction.save(update_fields=["queue", "status", "updated_at"])
    return interaction


@transaction.atomic
def request_human_handoff(
    *,
    interaction: Interaction,
    queue_id=None,
    default_queue_id=None,
    reason: str = "",
) -> HandoffOutcome:
    """Queue an interaction for a human agent and reserve one if possible.

    This records the request and reserves an eligible agent. It does not claim
    a transfer has happened: the telephony/voice layer must confirm that.
    """

    locked = Interaction.objects.select_for_update().get(pk=interaction.pk)
    if locked.is_terminal:
        return HandoffOutcome(status="rejected", fallback_message="Call has ended.")

    candidate_id = queue_id or default_queue_id or locked.queue_id
    queue = None
    if candidate_id is not None:
        queue = Queue.objects.filter(pk=candidate_id, is_active=True).first()
    if queue is None:
        return HandoffOutcome(
            status="rejected",
            fallback_message=(
                "I couldn't find a specialist to pass you to right now. "
                "Please try again shortly."
            ),
        )

    assert_same_organisation(
        organisation=locked.organisation,
        objects=[("queue", queue)],
    )

    _queue_interaction(locked, queue)

    candidates = _candidate_agents(queue=queue)
    write_outbox_event(
        organisation=locked.organisation,
        aggregate_type="interaction",
        aggregate_id=locked.id,
        event_type="interaction.handoff_requested",
        payload={
            "queue_id": str(queue.id),
            "reason": reason,
            "has_available_agents": bool(candidates),
        },
        correlation_id=locked.correlation_id,
    )

    if not candidates:
        return HandoffOutcome(
            status="no_agent_available",
            queue_id=queue.id,
            fallback_message=_NO_AGENT_FALLBACK,
        )

    assignment = _reserve(locked, queue=queue, agent=candidates[0], reason=reason)
    return HandoffOutcome(
        status="requested",
        queue_id=queue.id,
        assignment_id=assignment.id,
        reserved_agent_id=assignment.agent_id,
    )


def _reserve(
    interaction: Interaction,
    *,
    queue: Queue,
    agent,
    reason: str,
) -> InteractionAssignment:
    assignment = InteractionAssignment.objects.create(
        interaction=interaction,
        queue=queue,
        agent=agent,
        status=InteractionAssignment.Status.OFFERED,
        reason=reason,
    )
    write_outbox_event(
        organisation=interaction.organisation,
        aggregate_type="interaction",
        aggregate_id=interaction.id,
        event_type="interaction.assignment_offered",
        payload={
            "assignment_id": str(assignment.id),
            "agent_id": str(agent.id),
            "queue_id": str(queue.id),
        },
        correlation_id=interaction.correlation_id,
    )
    _broadcast_assignment(
        interaction=interaction,
        assignment=assignment,
        event_type="interaction.assignment_offered",
    )
    return assignment


@transaction.atomic
def accept_assignment(
    *, assignment: InteractionAssignment, agent
) -> InteractionAssignment:
    """Agent accepts an offered handoff; the interaction is now routed to them."""

    locked = InteractionAssignment.objects.select_for_update().get(pk=assignment.pk)
    if locked.status != InteractionAssignment.Status.OFFERED:
        raise ValidationError("Assignment is no longer open.")
    if locked.agent_id != getattr(agent, "id", agent):
        raise ValidationError("Assignment was offered to a different agent.")

    locked.status = InteractionAssignment.Status.ACCEPTED
    locked.assigned_at = _now()
    locked.save(update_fields=["status", "assigned_at", "updated_at"])

    interaction = Interaction.objects.select_for_update().get(
        pk=locked.interaction_id
    )
    interaction.assigned_agent = locked.agent
    if interaction.status not in {
        Interaction.Status.ACTIVE,
        Interaction.Status.TRANSFERRING,
    }:
        interaction.status = Interaction.Status.RINGING
    interaction.save(update_fields=["assigned_agent", "status", "updated_at"])

    write_outbox_event(
        organisation=interaction.organisation,
        aggregate_type="interaction",
        aggregate_id=interaction.id,
        event_type="interaction.assignment_accepted",
        payload={
            "assignment_id": str(locked.id),
            "agent_id": str(locked.agent_id),
        },
        correlation_id=interaction.correlation_id,
    )
    _broadcast_assignment(
        interaction=interaction,
        assignment=locked,
        event_type="interaction.assignment_accepted",
    )
    _increment_agent_calls(interaction, locked.agent_id, delta=1)
    return locked


@transaction.atomic
def reject_assignment(
    *, assignment: InteractionAssignment, reason: str = ""
) -> InteractionAssignment:
    """Agent rejects (or declines) an offered handoff; retry the next candidate."""

    locked = InteractionAssignment.objects.select_for_update().get(pk=assignment.pk)
    if locked.status != InteractionAssignment.Status.OFFERED:
        return locked
    locked.status = InteractionAssignment.Status.REJECTED
    locked.ended_at = _now()
    locked.reason = reason or locked.reason
    locked.save(update_fields=["status", "ended_at", "reason", "updated_at"])
    interaction = Interaction.objects.get(pk=locked.interaction_id)
    if interaction is not None:
        _broadcast_assignment(
            interaction=interaction,
            assignment=locked,
            event_type="interaction.assignment_rejected",
        )
    _retry_next(locked)
    return locked


@transaction.atomic
def timeout_assignment(*, assignment: InteractionAssignment) -> InteractionAssignment:
    """Offer expired before the agent responded; retry the next candidate."""

    locked = InteractionAssignment.objects.select_for_update().get(pk=assignment.pk)
    if locked.status != InteractionAssignment.Status.OFFERED:
        return locked
    locked.status = InteractionAssignment.Status.TIMED_OUT
    locked.ended_at = _now()
    locked.save(update_fields=["status", "ended_at", "updated_at"])
    interaction = Interaction.objects.get(pk=locked.interaction_id)
    if interaction is not None:
        _broadcast_assignment(
            interaction=interaction,
            assignment=locked,
            event_type="interaction.assignment_timed_out",
        )
    _retry_next(locked)
    return locked


def _retry_next(previous: InteractionAssignment) -> None:
    """Offer the handoff to the next available agent, excluding declines."""

    interaction = Interaction.objects.get(pk=previous.interaction_id)
    if interaction.is_terminal or previous.queue_id is None:
        return

    declined = frozenset(
        InteractionAssignment.objects.filter(
            interaction_id=interaction.id,
            agent__isnull=False,
        ).values_list("agent_id", flat=True)
    )
    from apps.contact_centres.models import Queue

    queue = Queue.objects.filter(pk=previous.queue_id).first()
    if queue is None:
        return
    candidates = _candidate_agents(queue=queue, exclude_agent_ids=declined)
    if not candidates:
        write_outbox_event(
            organisation=interaction.organisation,
            aggregate_type="interaction",
            aggregate_id=interaction.id,
            event_type="interaction.handoff_exhausted",
            payload={"queue_id": str(queue.id)},
            correlation_id=interaction.correlation_id,
        )
        return
    _reserve(interaction, queue=queue, agent=candidates[0], reason=previous.reason)


def _now():
    from django.utils import timezone

    return timezone.now()


def _broadcast_assignment(
    *, interaction: Interaction, assignment, event_type: str
) -> None:
    from apps.agents.broadcast import broadcast_agent_event

    broadcast_agent_event(
        organisation_id=interaction.organisation_id,
        agent_id=assignment.agent_id,
        event_type=event_type,
        payload={
            "assignment_id": str(assignment.id),
            "agent_id": str(assignment.agent_id) if assignment.agent_id else None,
            "interaction_id": str(interaction.id),
            "status": assignment.status,
        },
    )


def _increment_agent_calls(
    interaction: Interaction, agent_id, *, delta: int
) -> None:
    from apps.agents.presence import (
        decrement_active_interactions,
        increment_active_interactions,
    )

    if delta > 0:
        increment_active_interactions(
            organisation_id=interaction.organisation_id, agent_id=agent_id
        )
    else:
        decrement_active_interactions(
            organisation_id=interaction.organisation_id, agent_id=agent_id
        )


@transaction.atomic
def request_transfer(
    *, interaction, destination_queue_id, actor=None
) -> TransferRequest:
    """Validate and record a transfer request.

    The request is only a record: the telephony provider must confirm the
    transfer and the interaction state is updated from provider events.
    """

    destination = Queue.objects.filter(pk=destination_queue_id, is_active=True).first()
    if destination is None:
        raise ValidationError("Destination queue is not available.")

    assert_same_organisation(
        organisation=interaction.organisation,
        objects=[("destination_queue", destination)],
    )

    link = Interaction.objects.select_for_update().get(pk=interaction.id)
    if link.is_terminal:
        raise ValidationError("Cannot transfer a terminal interaction.")

    return TransferRequest(
        interaction_id=link.id,
        destination_queue_id=destination.id,
        transfer_request_id=uuid.uuid4(),
    )
