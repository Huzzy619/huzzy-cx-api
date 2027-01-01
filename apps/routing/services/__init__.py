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

Assignment state changes are short ``atomic_core`` units; the dashboard
pushes, presence counters and Redis reservation release run after commit.
"""

import uuid
from dataclasses import dataclass

from django.utils import timezone

from apps.common.db import atomic_core
from apps.common.exceptions import ValidationError
from apps.common.outbox import write_outbox_event
from apps.common.tenancy import assert_same_organisation
from apps.contact_centres.models import Queue
from apps.interactions.models import Interaction, InteractionAssignment
from apps.interactions.state import is_transition_allowed
from apps.routing.screen_pop import publish_workspace_frame
from apps.routing.services.escalate import (
    HandoffOutcome,
    escalate_interaction,
    release_reservation,
)


@dataclass(frozen=True)
class TransferRequest:
    interaction_id: uuid.UUID
    destination_queue_id: uuid.UUID
    transfer_request_id: uuid.UUID


async def request_human_handoff(
    *,
    interaction: Interaction,
    queue_id=None,
    default_queue_id=None,
    reason: str = "",
) -> HandoffOutcome:
    """Reserve one human with the Lua lock, or overflow."""

    return await escalate_interaction(
        interaction=interaction,
        queue_id=queue_id,
        default_queue_id=default_queue_id,
        reason=reason,
    )


@atomic_core
def _accept(
    *, assignment_id, agent_id
) -> tuple[InteractionAssignment, Interaction, bool]:
    """Returns the assignment, the interaction and whether this call accepted it.

    Accepting again what this agent already accepted is not an error: a phone
    that retries over a flaky network (or taps Accept on a push after accepting
    on the Desk) gets the same answer, and nothing is counted twice (M06).
    """

    locked = InteractionAssignment.objects.select_for_update().get(pk=assignment_id)
    if locked.agent_id != agent_id:
        raise ValidationError("Assignment was offered to a different agent.")
    if locked.status == InteractionAssignment.Status.ACCEPTED:
        return locked, Interaction.objects.get(pk=locked.interaction_id), False
    if locked.status != InteractionAssignment.Status.OFFERED:
        raise ValidationError("Assignment is no longer open.")

    locked.status = InteractionAssignment.Status.ACCEPTED
    locked.assigned_at = timezone.now()
    locked.save(update_fields=["status", "assigned_at", "updated_at"])

    interaction = Interaction.objects.select_for_update().get(pk=locked.interaction_id)
    interaction.assigned_agent_id = locked.agent_id
    if is_transition_allowed(interaction.status, Interaction.Status.IN_PROGRESS):
        interaction.status = Interaction.Status.IN_PROGRESS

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

    return locked, interaction, True


async def accept_assignment(
    *, assignment: InteractionAssignment, agent, device_session_id=None
) -> InteractionAssignment:
    """Agent accepts an offered handoff; the interaction is now routed to them."""

    from apps.routing.offer_push import notify_offer_closed

    accepted, interaction, fresh = await _accept(
        assignment_id=assignment.pk, agent_id=getattr(agent, "id", agent)
    )
    if not fresh:
        return accepted

    await _broadcast_assignment(
        interaction=interaction,
        assignment=accepted,
        event_type="interaction.assignment_accepted",
    )

    await _increment_agent_calls(interaction, accepted.agent_id, delta=1)

    # The agent's other screens drop the offer card and banner (M06).
    await publish_workspace_frame(
        organisation_id=interaction.organisation_id,
        agent_id=accepted.agent_id,
        frame="offer.cancelled",
        payload={
            "assignment_id": str(accepted.id),
            "interaction_id": str(interaction.id),
            "reason": "accepted",
        },
    )

    await notify_offer_closed(
        accepted,
        organisation_id=interaction.organisation_id,
        reason="accepted",
        except_session=device_session_id,
    )

    return accepted


@atomic_core
def _close_offer(
    *, assignment_id, status: str, reason: str | None
) -> tuple[InteractionAssignment, Interaction | None]:
    """Close an open offer; the interaction is ``None`` if it was already closed."""

    locked = InteractionAssignment.objects.select_for_update().get(pk=assignment_id)
    if locked.status != InteractionAssignment.Status.OFFERED:
        return locked, None

    locked.status = status
    locked.ended_at = timezone.now()
    fields = ["status", "ended_at", "updated_at"]

    if reason is not None:
        locked.reason = reason or locked.reason
        fields.append("reason")

    locked.save(update_fields=fields)
    return locked, Interaction.objects.get(pk=locked.interaction_id)


async def _after_offer_closed(
    assignment: InteractionAssignment,
    interaction: Interaction,
    *,
    event_type: str,
    reason: str,
) -> None:
    from apps.routing.offer_push import notify_offer_closed

    await _broadcast_assignment(
        interaction=interaction, assignment=assignment, event_type=event_type
    )
    timed_out = event_type == "interaction.assignment_timed_out"
    await publish_workspace_frame(
        organisation_id=interaction.organisation_id,
        agent_id=assignment.agent_id,
        # MOB-BE-22: a timeout is its own frame, so screens can say "expired".
        frame="offer.expired" if timed_out else "offer.cancelled",
        payload={
            "assignment_id": str(assignment.id),
            "interaction_id": str(interaction.id),
            "reason": reason,
        },
    )

    await notify_offer_closed(
        assignment,
        organisation_id=interaction.organisation_id,
        reason="expired" if timed_out else "declined",
    )

    await release_reservation(assignment=assignment)
    await _retry_next(assignment)


async def reject_assignment(
    *, assignment: InteractionAssignment, reason: str = ""
) -> InteractionAssignment:
    """Agent rejects (or declines) an offered handoff; retry the next candidate."""

    locked, interaction = await _close_offer(
        assignment_id=assignment.pk,
        status=InteractionAssignment.Status.REJECTED,
        reason=reason,
    )
    if interaction is not None:
        await _after_offer_closed(
            locked,
            interaction,
            event_type="interaction.assignment_rejected",
            reason=reason,
        )

    return locked


async def timeout_assignment(
    *, assignment: InteractionAssignment
) -> InteractionAssignment:
    """Offer expired before the agent responded; retry the next candidate."""

    locked, interaction = await _close_offer(
        assignment_id=assignment.pk,
        status=InteractionAssignment.Status.TIMED_OUT,
        reason=None,
    )
    if interaction is not None:
        await _after_offer_closed(
            locked,
            interaction,
            event_type="interaction.assignment_timed_out",
            reason="timeout",
        )

    return locked


async def _retry_next(previous: InteractionAssignment) -> None:
    """Offer the handoff to the next available agent, excluding declines."""

    interaction = await Interaction.objects.aget(pk=previous.interaction_id)
    if interaction.is_terminal or previous.queue_id is None:
        return

    declined = frozenset(
        [
            agent_id
            async for agent_id in InteractionAssignment.objects.filter(
                interaction_id=interaction.id,
                agent__isnull=False,
            ).values_list("agent_id", flat=True)
        ]
    )

    await escalate_interaction(
        interaction=interaction,
        queue_id=previous.queue_id,
        reason=previous.reason,
        exclude_agent_ids=declined,
    )


async def _broadcast_assignment(
    *, interaction: Interaction, assignment, event_type: str
) -> None:
    from apps.agents.broadcast import broadcast_agent_event

    await broadcast_agent_event(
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


async def _increment_agent_calls(
    interaction: Interaction, agent_id, *, delta: int
) -> None:
    from apps.agents.presence import (
        decrement_active_interactions,
        increment_active_interactions,
    )

    if delta > 0:
        await increment_active_interactions(
            organisation_id=interaction.organisation_id, agent_id=agent_id
        )
    else:
        await decrement_active_interactions(
            organisation_id=interaction.organisation_id, agent_id=agent_id
        )


@atomic_core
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
