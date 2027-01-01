"""Take over a digital conversation (M09).

A voice takeover is an intervention mode (the room changes, see intervention.py).
A WhatsApp or other digital conversation has no room: taking it over moves its
ownership from the agent to the supervisor, who then replies from the Desk.
"""

from __future__ import annotations

import logging
import uuid

from django.utils import timezone

from apps.agents.presence import (
    decrement_active_interactions,
    increment_active_interactions,
)
from apps.agents.services.intervention import ENDED_STATUSES, check_intervention_scope
from apps.audit.models import arecord_audit_event
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.interactions.models import (
    Interaction,
    InteractionAssignment,
    InteractionEvent,
)
from apps.routing.screen_pop import publish_workspace_frame
from apps.routing.services.desk import agent_for_principal
from apps.routing.services.escalate import step
from apps.voice_agents.services.sessions.facade import mark_ai_leg_ended

logger = logging.getLogger(__name__)

TAKEN_OVER = "taken_over"


async def take_over_conversation(
    *, organisation_id, user_id, role: str, interaction_id
) -> dict:
    """Move a written conversation from whoever has it to this supervisor.

    Calls are refused here because they need the audio room; see
    ``intervention.py``. When someone else had it, their assignment is ended, their
    workload count goes down and their screen is told, before the supervisor's own
    assignment is created.
    """

    interaction = await (
        Interaction.objects.filter(pk=interaction_id, organisation_id=organisation_id)
        .select_related("organisation")
        .afirst()
    )
    if interaction is None:
        raise NotFoundError("Interaction not found.")
    if interaction.channel == Interaction.Channel.VOICE:
        raise ValidationError("Take over a call from the intervention screen.")
    if interaction.status in ENDED_STATUSES or interaction.ended_at:
        raise ValidationError("This conversation has ended.")

    await check_intervention_scope(
        organisation_id=organisation_id,
        user_id=user_id,
        role=role,
        interaction=interaction,
        mode="takeover",
    )

    supervisor = await agent_for_principal(
        organisation_id=organisation_id, user_id=user_id
    )

    current = await (
        InteractionAssignment.objects.filter(
            interaction=interaction,
            status=InteractionAssignment.Status.ACCEPTED,
            ended_at__isnull=True,
        )
        .order_by("-assigned_at")
        .afirst()
    )
    if current is not None and current.agent_id == supervisor.id:
        return _result(interaction, current)

    now = timezone.now()

    if current is not None:
        current.status = InteractionAssignment.Status.ENDED
        current.ended_at = now
        current.reason = TAKEN_OVER
        await current.asave(
            update_fields=["status", "ended_at", "reason", "updated_at"]
        )
        await decrement_active_interactions(
            organisation_id=organisation_id, agent_id=current.agent_id
        )

        # The agent's Desk closes the thread and says who took it.
        await publish_workspace_frame(
            organisation_id=organisation_id,
            frame="interaction.taken_over",
            payload={"interaction_id": str(interaction.id)},
            agent_id=current.agent_id,
        )

    mine = await InteractionAssignment.objects.acreate(
        interaction=interaction,
        queue_id=interaction.queue_id,
        agent=supervisor,
        status=InteractionAssignment.Status.ACCEPTED,
        assigned_at=now,
        reason=TAKEN_OVER,
    )

    await increment_active_interactions(
        organisation_id=organisation_id, agent_id=supervisor.id
    )

    if current is None:
        # The AI agent had it: it now stays silent, and the supervisor can finish.
        await _mark_with_person(interaction.pk)
        await mark_ai_leg_ended(interaction_id=interaction.pk)

    await _record(interaction, user_id=user_id, previous=current)
    logger.info("conversation taken over interaction=%s", interaction.id)

    return _result(interaction, mine)


@atomic_core
def _mark_with_person(interaction_id) -> None:
    locked = Interaction.objects.select_for_update().get(pk=interaction_id)
    for status in (Interaction.Status.QUEUED, Interaction.Status.IN_PROGRESS):
        step(locked, status)


def _result(interaction: Interaction, assignment: InteractionAssignment) -> dict:
    return {
        "interaction_id": str(interaction.id),
        "assignment_id": str(assignment.id),
    }


async def _record(
    interaction: Interaction, *, user_id, previous: InteractionAssignment | None
) -> None:
    payload = {
        "supervisor_user_id": str(user_id),
        "previous_agent_id": str(previous.agent_id) if previous else None,
    }
    await InteractionEvent.objects.acreate(
        organisation_id=interaction.organisation_id,
        interaction=interaction,
        source=InteractionEvent.Source.AGENT,
        source_scope="takeover",
        source_event_id=f"takeover:{uuid.uuid4()}",
        event_type="conversation.taken_over",
        occurred_at=timezone.now(),
        payload=payload,
    )

    await arecord_audit_event(
        organisation=interaction.organisation,
        actor_type="user",
        actor_id=str(user_id),
        action="interaction.taken_over",
        resource_type="interaction",
        resource_id=str(interaction.id),
        metadata=payload,
    )
