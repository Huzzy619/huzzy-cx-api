"""Hold, resume, end and rejoin for a desk agent's voice leg (M07, MOB-BE-44/45).

Hold audio: the voice worker is dispatched into the room in ``hold`` mode and
loops its built-in hold music to the customer; resume removes it again (the
same removal as when an agent accepts). If the worker can't be dispatched the
hold still applies and the response says the customer hears silence.

Hold does not change the interaction's status: a handed-off call stays
``in_progress`` (so wrap-up and re-queue rules are unchanged). Hold start and
end are agent events on the timeline, and the flag lives with the call.
"""

from __future__ import annotations

import logging
import uuid

from django.conf import settings
from django.utils import timezone

from apps.audit.models import arecord_audit_event
from apps.common.exceptions import NotFoundError, ValidationError
from apps.interactions.models import (
    Interaction,
    InteractionAssignment,
    InteractionEvent,
)
from apps.routing import calls
from apps.routing.bridge import drop_ai_from_live_room, mint_room_token
from apps.telephony.services.livekit.media_plane import SELF_HOSTED, media_plane
from apps.voice_agents.models import VoiceSession
from apps.workforce.models import AgentProfile

logger = logging.getLogger(__name__)

HOLD_MODE = "hold"


async def _live_leg(*, agent: AgentProfile, interaction_id):
    """The agent's accepted assignment on a live voice interaction, and its session."""

    assignment = (
        await InteractionAssignment.objects.filter(
            interaction_id=interaction_id,
            agent=agent,
            status=InteractionAssignment.Status.ACCEPTED,
            ended_at__isnull=True,
        )
        .select_related("interaction", "interaction__organisation")
        .order_by("-assigned_at")
        .afirst()
    )
    if assignment is None:
        raise NotFoundError("You are not on this call.")

    session = await (
        VoiceSession.objects.filter(interaction_id=interaction_id)
        .order_by("-started_at", "-created_at")
        .afirst()
    )
    if session is None or not session.room_name:
        raise ValidationError("This conversation has no live call.")

    return assignment, assignment.interaction, session


async def _event(interaction: Interaction, event_type: str, payload: dict) -> None:
    """An agent event for the timeline; it never moves the interaction's status."""

    await InteractionEvent.objects.acreate(
        organisation_id=interaction.organisation_id,
        interaction=interaction,
        source=InteractionEvent.Source.AGENT,
        source_scope="call_controls",
        source_event_id=f"{event_type}:{uuid.uuid4()}",
        event_type=event_type,
        occurred_at=timezone.now(),
        payload=payload,
    )


async def _audit(
    interaction: Interaction, *, user_id, action: str, metadata: dict
) -> None:
    await arecord_audit_event(
        organisation=interaction.organisation,
        actor_type="user",
        actor_id=str(user_id),
        action=action,
        resource_type="Interaction",
        resource_id=str(interaction.id),
        metadata=metadata,
    )


async def _start_hold_audio(session: VoiceSession, interaction: Interaction) -> bool:
    control = media_plane(session.media_plane or SELF_HOSTED).control()
    if control is None:
        return False

    agent_name = settings.VOICE_AGENT_NAME

    try:
        await control.create_agent_dispatch(
            room_name=session.room_name,
            agent_name=agent_name,
            metadata={
                "mode": HOLD_MODE,
                "organisation_id": str(interaction.organisation_id),
                "interaction_id": str(interaction.id),
                "room_name": session.room_name,
            },
        )
    except Exception:  # noqa: BLE001 - hold still applies; the response says so
        logger.exception("Hold audio dispatch failed for %s", session.room_name)
        return False

    return True


async def _stop_hold_audio(session: VoiceSession) -> None:
    try:
        await drop_ai_from_live_room(
            media_plane(session.media_plane or SELF_HOSTED), session.room_name
        )
    except Exception:  # noqa: BLE001 - the agent is back either way
        logger.exception("Could not remove hold audio from %s", session.room_name)


def _state(interaction: Interaction, *, on_hold: bool, audio: bool) -> dict:
    return {
        "interaction_id": str(interaction.id),
        "status": "on_hold" if on_hold else "active",
        "hold_audio": audio,
    }


async def hold_call(*, agent: AgentProfile, interaction_id, user_id) -> dict:
    _assignment, interaction, session = await _live_leg(
        agent=agent, interaction_id=interaction_id
    )
    if interaction.status not in calls.LIVE_STATUSES:
        raise ValidationError("Only a live call can be put on hold.")
    if await calls.is_on_hold(interaction.id):
        return _state(interaction, on_hold=True, audio=True)

    audio = await _start_hold_audio(session, interaction)
    await calls.set_hold(interaction.id, True)

    await _event(
        interaction,
        "call.hold_started",
        {"agent_id": str(agent.id), "hold_audio": audio},
    )

    await _audit(
        interaction,
        user_id=user_id,
        action="interaction.hold",
        metadata={"hold_audio": audio},
    )

    return _state(interaction, on_hold=True, audio=audio)


async def resume_call(*, agent: AgentProfile, interaction_id, user_id) -> dict:
    _assignment, interaction, session = await _live_leg(
        agent=agent, interaction_id=interaction_id
    )
    if not await calls.is_on_hold(interaction.id):
        return _state(interaction, on_hold=False, audio=False)

    await _stop_hold_audio(session)
    await calls.set_hold(interaction.id, False)
    await _event(interaction, "call.hold_ended", {"agent_id": str(agent.id)})
    await _audit(interaction, user_id=user_id, action="interaction.resume", metadata={})

    return _state(interaction, on_hold=False, audio=False)


async def end_call(*, agent: AgentProfile, interaction_id) -> dict:
    """The agent hung up: no rejoin grace, and the customer's leg ends now."""

    from apps.voice_agents.services.sessions.facade import end_human_leg
    from apps.voice_agents.services.sessions.hangup import hang_up_call

    _assignment, interaction, session = await _live_leg(
        agent=agent, interaction_id=interaction_id
    )
    await calls.mark_ended(session.room_name, agent.id)

    if await calls.is_on_hold(interaction.id):
        await _stop_hold_audio(session)
        await calls.set_hold(interaction.id, False)

    if session.status not in {VoiceSession.Status.ENDED, VoiceSession.Status.FAILED}:
        await hang_up_call(session)
        await end_human_leg(session=session, reason="agent_ended")

    return {
        "interaction_id": str(interaction.id),
        "status": "ended",
        "hold_audio": False,
    }


async def rejoin_call(
    *, agent: AgentProfile, interaction_id, device_session_id
) -> dict:
    """A fresh token for the same identity: LiveKit replaces any stale participant."""

    assignment, interaction, session = await _live_leg(
        agent=agent, interaction_id=interaction_id
    )
    if interaction.status not in calls.LIVE_STATUSES:
        raise ValidationError("This call has ended.")

    leg = await calls.get_leg(session.room_name, agent.id)
    if leg is not None and leg.ended:
        raise ValidationError("This call has ended.")

    plane = media_plane(session.media_plane or SELF_HOSTED)
    token = mint_room_token(
        plane=plane,
        room_name=session.room_name,
        identity=f"{calls.DESK_PREFIX}{agent.id}",
        publish=True,
    )

    await calls.remember_leg(
        organisation_id=interaction.organisation_id,
        agent_id=agent.id,
        interaction_id=interaction.id,
        assignment_id=assignment.id,
        room_name=session.room_name,
        device_session_id=device_session_id,
    )

    return {
        "interaction_id": str(interaction.id),
        "assignment_id": str(assignment.id),
        "room_name": session.room_name,
        "token": token,
        "media_url": plane.public_url,
        "on_hold": await calls.is_on_hold(interaction.id),
    }
