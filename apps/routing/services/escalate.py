"""Path A reservation: open hours, Lua lock, offer, or overflow.

Overflow records the queue action. It does not dial a callback or send SMS.

The Redis reservation and the dashboard pushes are network I/O, so they run
outside the database transaction: the agent is reserved first, the offer is
then committed in a short ``atomic_core``, and the push follows the commit.
"""

import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from django.utils import timezone

from apps.common.db import atomic_core
from apps.common.outbox import write_outbox_event
from apps.common.tenancy import assert_same_organisation
from apps.contact_centres.models import Queue
from apps.interactions.models import Interaction, InteractionAssignment
from apps.interactions.services.lifecycle.events import STATUS_EVENT_TYPES
from apps.interactions.state import is_transition_allowed
from apps.routing.locks import ranked_available, reserve_agent, unlock_agent
from apps.routing.models import RoutingAttempt
from apps.workforce.models import AgentProfile

logger = logging.getLogger(__name__)

AGENT_RESERVED = "AGENT_RESERVED"
OVERFLOW = "OVERFLOW"

_CALL_ENDED = "Call has ended."
# Only what is certain: the AI agent then adds the business's own follow-up.
_NO_AGENT_FALLBACK = "All our specialists are busy right now."
_NO_QUEUE_FALLBACK = (
    "I couldn't find a specialist to pass you to right now. Please try again shortly."
)


@dataclass(frozen=True)
class HandoffOutcome:
    status: Literal["AGENT_RESERVED", "OVERFLOW", "rejected"]
    queue_id: uuid.UUID | None = None
    fallback_message: str = ""
    assignment_id: uuid.UUID | None = None
    reserved_agent_id: uuid.UUID | None = None
    overflow_action: str = ""

    @property
    def is_reserved(self) -> bool:
        return self.status == AGENT_RESERVED and self.assignment_id is not None


def queue_is_open(queue: Queue, *, now: datetime | None = None) -> bool:
    """Whether the queue is within its hours, in the contact centre's time zone.

    No hours set means always open. A day missing from the hours means closed.
    """

    hours = queue.business_hours or {}
    if not hours:
        return True

    centre_tz = "Africa/Lagos"

    if queue.contact_centre_id and getattr(queue, "contact_centre", None):
        centre_tz = queue.contact_centre.timezone or centre_tz

    try:
        zone = ZoneInfo(centre_tz)
    except Exception:
        zone = ZoneInfo("Africa/Lagos")

    local = (now or timezone.now()).astimezone(zone)
    window = hours.get(local.strftime("%a").lower()[:3])
    if not window or len(window) != 2:
        return False

    start = datetime.strptime(window[0], "%H:%M").time()
    end = datetime.strptime(window[1], "%H:%M").time()

    return start <= local.time() <= end


def step(interaction: Interaction, target: str) -> None:
    if interaction.status == target:
        return
    if not is_transition_allowed(interaction.status, target):
        return

    interaction.status = target
    interaction.save(update_fields=["status", "updated_at"])
    event_type = STATUS_EVENT_TYPES.get(target)
    if event_type:
        write_outbox_event(
            organisation=interaction.organisation,
            aggregate_type="interaction",
            aggregate_id=interaction.id,
            event_type=event_type,
            payload={
                "channel": interaction.channel,
                "direction": interaction.direction,
                "status": interaction.status,
            },
            correlation_id=interaction.correlation_id,
        )


def _enter_ringing(interaction: Interaction, queue: Queue) -> None:
    interaction.queue_id = queue.id
    interaction.save(update_fields=["queue", "updated_at"])
    step(interaction, Interaction.Status.QUEUED)
    step(interaction, Interaction.Status.RINGING)


async def _eligible(queue: Queue, *, exclude: frozenset) -> list:
    """Agents who could take a conversation from this queue, best first.

    They must meet every skill the queue asks for. For "longest idle" the order
    comes from Redis, and anyone missing there goes last.
    """

    from apps.agents.models import AgentQueueMembership

    requirements = [row async for row in queue.requirements.all()]

    memberships = (
        AgentQueueMembership.objects.select_related("agent")
        .prefetch_related("agent__skill_assignments")
        .filter(queue=queue, agent__status=AgentProfile.Status.ACTIVE)
        .order_by("priority", "agent_id")
    )

    agents = []
    async for membership in memberships:
        agent = membership.agent
        if agent.id in exclude:
            continue
        if requirements and not _meets(agent, requirements):
            continue

        agents.append(agent)

    if queue.routing_strategy == Queue.RoutingStrategy.LONGEST_IDLE:
        ranked = await ranked_available(queue.id)
        order = {agent_id: index for index, agent_id in enumerate(ranked)}
        agents.sort(key=lambda agent: order.get(str(agent.id), 10**9))

    return agents


def _meets(agent, requirements) -> bool:
    levels = {row.skill_id: row.proficiency for row in agent.skill_assignments.all()}
    return all(
        levels.get(req.skill_id, 0) >= req.min_proficiency for req in requirements
    )


def _record_attempt(
    *,
    interaction,
    queue,
    outcome: str,
    agent=None,
    ranking: list,
    started: float,
) -> None:
    RoutingAttempt.objects.create(
        organisation=interaction.organisation,
        interaction=interaction,
        queue=queue,
        selected_agent=agent,
        outcome=outcome,
        candidate_ranking=ranking,
        evaluation_latency_ms=(time.perf_counter() - started) * 1000,
        correlation_id=interaction.correlation_id,
    )


def _handoff_requested(interaction, queue, *, reason: str, has_agents: bool) -> None:
    write_outbox_event(
        organisation=interaction.organisation,
        aggregate_type="interaction",
        aggregate_id=interaction.id,
        event_type="interaction.handoff_requested",
        payload={
            "queue_id": str(queue.id),
            "reason": reason,
            "has_available_agents": has_agents,
        },
        correlation_id=interaction.correlation_id,
    )


def _locked(interaction_id) -> Interaction:
    return (
        Interaction.objects.select_for_update(of=("self",))
        .select_related("organisation")
        .get(pk=interaction_id)
    )


@atomic_core
def _commit_overflow(
    *,
    interaction_id,
    queue_id,
    reason: str,
    ranking: list,
    started: float,
    message: str,
    handoff_requested: bool,
) -> HandoffOutcome:
    interaction = _locked(interaction_id)
    if interaction.is_terminal:
        return HandoffOutcome(status="rejected", fallback_message=_CALL_ENDED)

    queue = Queue.objects.get(pk=queue_id)

    if handoff_requested:
        _handoff_requested(interaction, queue, reason=reason, has_agents=bool(ranking))

    _record_attempt(
        interaction=interaction,
        queue=queue,
        outcome=RoutingAttempt.Outcome.OVERFLOWED,
        ranking=ranking,
        started=started,
    )

    write_outbox_event(
        organisation=interaction.organisation,
        aggregate_type="interaction",
        aggregate_id=interaction.id,
        event_type="interaction.overflow",
        payload={
            "queue_id": str(queue.id),
            "overflow_action": queue.overflow_action,
        },
        correlation_id=interaction.correlation_id,
    )

    logger.info(
        "handoff overflow queue=%s action=%s correlation=%s",
        queue.id,
        queue.overflow_action,
        interaction.correlation_id,
    )

    return HandoffOutcome(
        status=OVERFLOW,
        queue_id=queue.id,
        fallback_message=message,
        overflow_action=queue.overflow_action,
    )


@atomic_core
def _commit_offer(
    *,
    interaction_id,
    queue_id,
    agent_id,
    reason: str,
    ranking: list,
    started: float,
) -> tuple[Interaction, InteractionAssignment] | None:
    """Record a won reservation as an offer; ``None`` if the call has ended."""

    interaction = _locked(interaction_id)
    if interaction.is_terminal:
        return None

    queue = Queue.objects.get(pk=queue_id)
    agent = AgentProfile.objects.get(pk=agent_id)
    _handoff_requested(interaction, queue, reason=reason, has_agents=True)
    _enter_ringing(interaction, queue)

    assignment = InteractionAssignment.objects.create(
        interaction=interaction,
        queue=queue,
        agent=agent,
        status=InteractionAssignment.Status.OFFERED,
        reason=reason,
    )

    _record_attempt(
        interaction=interaction,
        queue=queue,
        outcome=RoutingAttempt.Outcome.RESERVED,
        agent=agent,
        ranking=ranking,
        started=started,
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

    return interaction, assignment


async def _publish_offer(interaction, assignment) -> None:
    from apps.agents.broadcast import broadcast_agent_event
    from apps.routing.screen_pop import build_screen_pop, publish_workspace_frame

    payload = {
        "assignment_id": str(assignment.id),
        "agent_id": str(assignment.agent_id),
        "interaction_id": str(interaction.id),
        "status": assignment.status,
        "screen_pop": await build_screen_pop(interaction),
    }

    await broadcast_agent_event(
        organisation_id=interaction.organisation_id,
        agent_id=assignment.agent_id,
        event_type="interaction.assignment_offered",
        payload=payload,
    )

    await publish_workspace_frame(
        organisation_id=interaction.organisation_id,
        agent_id=assignment.agent_id,
        frame="offer.created",
        payload=payload,
    )

    from apps.routing.offer_push import notify_offer_created

    await notify_offer_created(interaction, assignment)


async def _resolve_queue(interaction: Interaction, candidate_id) -> Queue | None:
    queues = Queue.objects.select_related("contact_centre").filter(is_active=True)
    queue = None

    if candidate_id is not None:
        queue = await queues.filter(pk=candidate_id).afirst()

    if queue is None and interaction.contact_centre_id:
        # Simulation / misconfigured agents: fall back to the centre's first queue.
        queue = (
            await queues.filter(contact_centre_id=interaction.contact_centre_id)
            .order_by("created_at")
            .afirst()
        )

    return queue


async def escalate_interaction(
    *,
    interaction: Interaction,
    queue_id=None,
    default_queue_id=None,
    reason: str = "",
    exclude_agent_ids: frozenset = frozenset(),
) -> HandoffOutcome:
    """Offer a conversation to the best free agent, or use the queue's overflow.

    Agents are tried in ranked order. Each is reserved first, so two conversations
    cannot both win the same person, and released if the call ended meanwhile. A
    closed queue goes straight to overflow. The caller always gets words to say,
    whatever happened.
    """

    started = time.perf_counter()
    current = await Interaction.objects.select_related("organisation").aget(
        pk=interaction.pk
    )
    if current.is_terminal:
        return HandoffOutcome(status="rejected", fallback_message=_CALL_ENDED)

    queue = await _resolve_queue(
        current, queue_id or default_queue_id or current.queue_id
    )
    if queue is None:
        return HandoffOutcome(status="rejected", fallback_message=_NO_QUEUE_FALLBACK)

    assert_same_organisation(
        organisation=current.organisation,
        objects=[("queue", queue)],
    )

    if not queue_is_open(queue):
        return await _commit_overflow(
            interaction_id=current.id,
            queue_id=queue.id,
            reason=reason,
            ranking=[],
            started=started,
            message="This queue is closed right now.",
            handoff_requested=False,
        )

    agents = await _eligible(queue, exclude=exclude_agent_ids)
    ranking = [str(agent.id) for agent in agents]
    for agent in agents:
        won, detail = await reserve_agent(
            agent_id=agent.id,
            queue_id=queue.id,
            interaction_id=current.id,
        )
        if not won:
            logger.info("reserve rejected agent=%s reason=%s", agent.id, detail)
            continue

        offered = await _commit_offer(
            interaction_id=current.id,
            queue_id=queue.id,
            agent_id=agent.id,
            reason=reason,
            ranking=ranking,
            started=started,
        )

        if offered is None:
            await _unlock(
                agent_id=agent.id, queue_id=queue.id, interaction_id=current.id
            )
            return HandoffOutcome(status="rejected", fallback_message=_CALL_ENDED)

        offered_interaction, assignment = offered
        await _publish_offer(offered_interaction, assignment)

        return HandoffOutcome(
            status=AGENT_RESERVED,
            queue_id=queue.id,
            assignment_id=assignment.id,
            reserved_agent_id=agent.id,
        )

    return await _commit_overflow(
        interaction_id=current.id,
        queue_id=queue.id,
        reason=reason,
        ranking=ranking,
        started=started,
        message=_NO_AGENT_FALLBACK,
        handoff_requested=True,
    )


async def offer_when_someone_is_free(*, interaction: Interaction, reason: str) -> bool:
    """Offer a conversation that found nobody before, only if someone can take it.

    Checking first keeps a waiting conversation from logging an overflow, and
    alerting people, every time it is tried.
    """

    current = await Interaction.objects.aget(pk=interaction.pk)
    queue = await _resolve_queue(current, current.queue_id)
    if queue is None or not queue_is_open(queue):
        return False
    if not await _eligible(queue, exclude=frozenset()):
        return False

    outcome = await escalate_interaction(
        interaction=current, queue_id=queue.pk, reason=reason
    )
    return outcome.status == AGENT_RESERVED


async def _unlock(*, agent_id, queue_id, interaction_id) -> None:
    try:
        await unlock_agent(
            agent_id=agent_id,
            queue_id=queue_id,
            interaction_id=interaction_id,
            idle_score=time.time(),
        )
    except Exception:
        logger.exception("Failed to unlock agent %s", agent_id)


async def release_reservation(*, assignment: InteractionAssignment) -> None:
    if assignment.agent_id is None or assignment.queue_id is None:
        return
    await _unlock(
        agent_id=assignment.agent_id,
        queue_id=assignment.queue_id,
        interaction_id=assignment.interaction_id,
    )
