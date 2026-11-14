"""Accept, reject, and wrap-up for the escalation desk."""

from __future__ import annotations

from django.conf import settings

from apps.agents.models import SupervisorIntervention
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.interactions.models import Interaction, InteractionAssignment
from apps.interactions.services.events import mark_completed
from apps.routing.bridge import (
    drop_ai_from_live_room,
    mint_room_token,
    remove_ai_participants,
)
from apps.routing.screen_pop import build_screen_pop
from apps.routing.services import accept_assignment, reject_assignment
from apps.routing.services.escalate import _step
from apps.voice_agents.models import VoiceSession
from apps.workforce.models import AgentProfile


def public_livekit_url() -> str:
    return getattr(settings, "LIVEKIT_PUBLIC_URL", "") or "ws://127.0.0.1:7880"


async def agent_for_principal(*, organisation_id, user_id) -> AgentProfile:
    agent = await AgentProfile.objects.filter(
        organisation_id=organisation_id,
        membership__user_id=user_id,
        status=AgentProfile.Status.ACTIVE,
    ).afirst()
    if agent is None:
        raise NotFoundError("No active agent profile for this user.")
    return agent


async def _room_name(interaction_id) -> str:
    session = await (
        VoiceSession.objects.filter(interaction_id=interaction_id)
        .order_by("-started_at")
        .afirst()
    )
    return session.room_name if session else ""


async def accept_offer(
    *,
    assignment_id,
    agent: AgentProfile,
    participants=None,
    remover=None,
) -> dict:
    assignment = await InteractionAssignment.objects.filter(pk=assignment_id).afirst()
    if assignment is None:
        raise NotFoundError("Offer not found.")
    accepted = await accept_assignment(assignment=assignment, agent=agent)
    room_name = await _room_name(accepted.interaction_id)
    token = (
        mint_room_token(
            room_name=room_name,
            identity=f"softphone-{agent.id}",
            publish=True,
        )
        if room_name
        else ""
    )
    removed: list[str] = []
    if participants is not None and remover is not None:
        removed = remove_ai_participants(room_name, participants, remover)
    elif room_name:
        removed = await drop_ai_from_live_room(room_name)
    return {
        "assignment_id": accepted.id,
        "interaction_id": accepted.interaction_id,
        "room_name": room_name,
        "token": token,
        "livekit_url": public_livekit_url(),
        "removed_identities": removed,
    }


async def list_offers(*, organisation_id, user_id) -> list[dict]:
    try:
        agent = await agent_for_principal(
            organisation_id=organisation_id, user_id=user_id
        )
    except NotFoundError:
        return []
    rows = InteractionAssignment.objects.filter(
        agent=agent,
        status=InteractionAssignment.Status.OFFERED,
    ).select_related("interaction", "queue")
    return [
        {
            "id": str(row.id),
            "interaction_id": str(row.interaction_id),
            "status": row.status,
            "queue_id": str(row.queue_id) if row.queue_id else None,
            "from_number": row.interaction.from_number,
            "customer_ref": row.interaction.customer_ref,
            "is_simulation": bool(row.interaction.is_simulation),
            "created_at": row.created_at,
        }
        async for row in rows
    ]


async def reject_offer(*, assignment_id, agent: AgentProfile, reason: str = "") -> dict:
    assignment = await InteractionAssignment.objects.filter(
        pk=assignment_id, agent=agent
    ).afirst()
    if assignment is None:
        raise NotFoundError("Offer not found.")
    rejected = await reject_assignment(assignment=assignment, reason=reason)
    return {"assignment_id": rejected.id, "status": rejected.status}


async def screen_pop_for(*, organisation_id, interaction_id) -> dict:
    interaction = await Interaction.objects.filter(
        pk=interaction_id, organisation_id=organisation_id
    ).afirst()
    if interaction is None:
        raise NotFoundError("Interaction not found.")
    return await build_screen_pop(interaction)


@atomic_core
def wrap_up_interaction(
    *,
    organisation_id,
    interaction_id,
    code: str,
    notes: str = "",
) -> Interaction:
    interaction = (
        Interaction.objects.select_for_update()
        .filter(pk=interaction_id, organisation_id=organisation_id)
        .first()
    )
    if interaction is None:
        raise NotFoundError("Interaction not found.")
    if interaction.status != Interaction.Status.IN_PROGRESS:
        raise ValidationError("Wrap-up is only available on a live human call.")
    metadata = dict(interaction.metadata or {})
    metadata["wrap_up_notes"] = notes
    interaction.metadata = metadata
    interaction.disposition_code = code
    interaction.save(update_fields=["metadata", "disposition_code", "updated_at"])
    _step(interaction, Interaction.Status.WRAP_UP)
    return mark_completed.sync(interaction_id=interaction.id)


async def listen_to_interaction(*, organisation_id, user_id, interaction_id) -> dict:
    interaction = await Interaction.objects.filter(
        pk=interaction_id, organisation_id=organisation_id
    ).afirst()
    if interaction is None:
        raise NotFoundError("Interaction not found.")
    room_name = await _room_name(interaction.id)
    token = (
        mint_room_token(
            room_name=room_name,
            identity=f"supervisor-{user_id}",
            publish=False,
        )
        if room_name
        else ""
    )
    await SupervisorIntervention.objects.acreate(
        organisation_id=organisation_id,
        interaction=interaction,
        supervisor_id=user_id,
        action="listen",
    )
    return {
        "room_name": room_name,
        "token": token,
        "can_publish": False,
        "livekit_url": public_livekit_url(),
    }
