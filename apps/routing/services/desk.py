"""Accept, reject, and wrap-up for the escalation desk."""

import logging
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from apps.agents.models import SupervisorIntervention
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.interactions.models import Interaction, InteractionAssignment
from apps.interactions.services.lifecycle.events import mark_completed
from apps.routing.bridge import drop_ai_from_live_room, mint_room_token
from apps.routing.context import handoff_reason, summary_line, verification_state
from apps.routing.screen_pop import build_screen_pop
from apps.routing.services import accept_assignment, reject_assignment
from apps.routing.services.escalate import step
from apps.telephony.services.livekit.media_plane import SELF_HOSTED, media_plane
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.facade import end_human_leg, mark_ai_leg_ended
from apps.voice_agents.services.sessions.hangup import hang_up_call
from apps.workforce.models import AgentProfile

logger = logging.getLogger(__name__)


async def agent_for_principal(*, organisation_id, user_id) -> AgentProfile:
    agent = await AgentProfile.objects.filter(
        organisation_id=organisation_id,
        membership__user_id=user_id,
        status=AgentProfile.Status.ACTIVE,
    ).afirst()
    if agent is None:
        raise NotFoundError("No active agent profile for this user.")

    return agent


async def _voice_session(interaction_id) -> VoiceSession | None:
    return await (
        VoiceSession.objects.filter(interaction_id=interaction_id)
        .order_by("-started_at", "-created_at")
        .afirst()
    )


async def accept_offer(
    *, assignment_id, agent: AgentProfile, device_session_id=None
) -> dict:
    """Put the agent who accepted into the live call.

    Media credentials are checked before accepting, so nobody wins a call they
    cannot join. The AI agent is then removed from the room. If that fails the
    person still joins, and the answer says so. From here on the person's side is
    transcribed.
    """

    assignment = await InteractionAssignment.objects.filter(pk=assignment_id).afirst()
    if assignment is None:
        raise NotFoundError("Offer not found.")

    session = await _voice_session(assignment.interaction_id)
    room_name = session.room_name if session else ""
    plane = media_plane(session.media_plane if session else SELF_HOSTED)

    if room_name:
        # Checked before accepting, so a misconfiguration leaves the offer open.
        plane.require_token_credentials()

    accepted = await accept_assignment(
        assignment=assignment, agent=agent, device_session_id=device_session_id
    )
    # Before the removal: the worker reports its job ended as soon as it is out.
    await mark_ai_leg_ended(interaction_id=accepted.interaction_id)
    token = ""
    removed: list[str] = []
    assistant_removed = True

    if room_name:
        token = mint_room_token(
            plane=plane,
            room_name=room_name,
            identity=f"softphone-{agent.id}",
            publish=True,
        )

        # A phone's leg gets a rejoin grace if the app dies mid-call (M07).
        from apps.routing.calls import remember_leg

        await remember_leg(
            organisation_id=agent.organisation_id,
            agent_id=agent.id,
            interaction_id=accepted.interaction_id,
            assignment_id=accepted.id,
            room_name=room_name,
            device_session_id=device_session_id,
        )

        try:
            removed = await drop_ai_from_live_room(plane, room_name)
        except Exception:  # noqa: BLE001 - the human still joins; say so
            logger.exception("Failed to remove the assistant from %s", room_name)
            assistant_removed = False

        if session is not None:
            await _transcribe_from_here(session, accepted.interaction_id)

    return {
        "assignment_id": accepted.id,
        "interaction_id": accepted.interaction_id,
        "room_name": room_name,
        "token": token,
        "media_url": plane.public_url,
        "removed_identities": removed,
        "assistant_removed": assistant_removed,
    }


async def _transcribe_from_here(session: VoiceSession, interaction_id) -> None:
    """The assistant's own transcript stops when it leaves the call."""

    from apps.telephony.services.direct_calls.person_call import send_scribe

    interaction = await Interaction.objects.aget(pk=interaction_id)

    try:
        await send_scribe(session=session, interaction=interaction)
    except Exception:  # noqa: BLE001 - the agent is on the call either way
        logger.exception("Could not transcribe the rest of %s", session.room_name)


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
    timeout = timedelta(seconds=offer_timeout_seconds())
    offers = []
    async for row in rows:
        session = await (
            VoiceSession.objects.filter(interaction_id=row.interaction_id)
            .order_by("-started_at")
            .afirst()
        )

        trace = list(session.decision_trace or []) if session else []
        offers.append(
            {
                "id": str(row.id),
                "interaction_id": str(row.interaction_id),
                # Voice offers become calls on the phone (M07).
                "channel": row.interaction.channel,
                "status": row.status,
                "queue_id": str(row.queue_id) if row.queue_id else None,
                "from_number": row.interaction.from_number,
                "customer_ref": row.interaction.customer_ref,
                "is_simulation": bool(row.interaction.is_simulation),
                "created_at": row.created_at,
                # Context before accept (SPACE-30).
                "expires_at": (row.created_at + timeout).isoformat(),
                "handoff_reason": handoff_reason(trace),
                "summary_line": summary_line(trace),
                "verification_state": await verification_state(row.interaction),
            }
        )

    return offers


def offer_timeout_seconds() -> int:
    return int(getattr(settings, "OFFER_TIMEOUT_SECONDS", 45) or 45)


async def expire_stale_offers() -> int:
    """Time out unanswered offers (INT-62); routing then offers the next agent."""

    from apps.routing.services import timeout_assignment

    cutoff = timezone.now() - timedelta(seconds=offer_timeout_seconds())
    stale = InteractionAssignment.objects.filter(
        status=InteractionAssignment.Status.OFFERED, created_at__lt=cutoff
    )
    count = 0
    async for assignment in stale:
        try:
            await timeout_assignment(assignment=assignment)
            count += 1
        except Exception:  # noqa: BLE001 - one bad row must not stop the sweep
            logger.exception("Could not time out offer %s", assignment.pk)

    return count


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


async def wrap_up_interaction(
    *,
    organisation_id,
    interaction_id,
    code: str,
    notes: str = "",
) -> Interaction:
    finished = await _complete_wrap_up(
        organisation_id=organisation_id,
        interaction_id=interaction_id,
        code=code,
        notes=notes,
    )

    # The agent may confirm before the caller has dropped.
    async for session in VoiceSession.objects.filter(
        interaction_id=interaction_id, ai_leg_ended_at__isnull=False
    ).exclude(status__in=[VoiceSession.Status.ENDED, VoiceSession.Status.FAILED]):
        # Disconnect a caller who is still in the room, then close our side.
        await hang_up_call(session)
        await end_human_leg(session=session, reason="wrap_up")

    return finished


@atomic_core
def _complete_wrap_up(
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

    if interaction.status not in {
        Interaction.Status.IN_PROGRESS,
        Interaction.Status.WRAP_UP,
    }:
        raise ValidationError("Wrap-up is only available on a live human call.")

    metadata = dict(interaction.metadata or {})
    metadata["wrap_up_notes"] = notes
    interaction.metadata = metadata
    interaction.disposition_code = code
    interaction.save(update_fields=["metadata", "disposition_code", "updated_at"])
    step(interaction, Interaction.Status.WRAP_UP)

    return mark_completed.sync(interaction_id=interaction.id)


async def listen_to_interaction(*, organisation_id, user_id, interaction_id) -> dict:
    interaction = await Interaction.objects.filter(
        pk=interaction_id, organisation_id=organisation_id
    ).afirst()
    if interaction is None:
        raise NotFoundError("Interaction not found.")

    session = await _voice_session(interaction.id)
    room_name = session.room_name if session else ""
    plane = media_plane(session.media_plane if session else SELF_HOSTED)
    token = (
        mint_room_token(
            plane=plane,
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
        "media_url": plane.public_url,
    }
