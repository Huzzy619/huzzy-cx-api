"""Supervisor interventions: start, change, stop and orphan close (S26).

Every call writes an audit row. The room is made to match the mode by the
LiveKit server API (``intervention_media.apply_mode``), never by the browser.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from django.utils import timezone

from apps.agents.models import AgentQueueMembership, SupervisorIntervention
from apps.agents.services.intervention_media import (
    InterventionMedia,
    apply_mode,
    mint_intervention_token,
    supervisor_identity,
)
from apps.audit.models import arecord_audit_event
from apps.common.exceptions import (
    NotFoundError,
    PermissionDeniedError,
    ServiceUnavailableError,
    ValidationError,
)
from apps.interactions.models import Interaction, InteractionAssignment
from apps.notifications.models import NotificationInboxItem
from apps.organisations.models import Organisation
from apps.routing.screen_pop import publish_workspace_frame
from apps.telephony.services.livekit.media_plane import (
    SELF_HOSTED,
    MediaPlane,
    media_plane,
)
from apps.voice_agents.models import VoiceSession

logger = logging.getLogger(__name__)

MODES = tuple(SupervisorIntervention.Mode.values)
INTERVENING_ROLES = frozenset({"supervisor", "qa", "owner"})
# Statuses after which nobody is left to intervene on.
ENDED_STATUSES = frozenset(
    {
        Interaction.Status.ENDED,
        Interaction.Status.WRAP_UP,
        Interaction.Status.PROCESSING,
        Interaction.Status.COMPLETED,
        Interaction.Status.FAILED,
        "abandoned",
    }
)
LIVE_STATUSES = frozenset(
    {
        Interaction.Status.IN_PROGRESS,
        Interaction.Status.ACTIVE,
        Interaction.Status.ON_HOLD,
        Interaction.Status.TRANSFERRING,
        Interaction.Status.QUEUED,
        Interaction.Status.ROUTING,
        Interaction.Status.RINGING,
    }
)
# Nothing is left open longer than this, even if no end signal ever arrives.
ORPHAN_MAX_AGE = timedelta(hours=4)


def media_for(plane: MediaPlane) -> InterventionMedia:
    return InterventionMedia(plane)


def monitor_visible_to_agent(organisation: Organisation) -> bool:
    """Tenant policy (INT-81). Off by default: Monitor is silent to the agent."""

    return bool((organisation.metadata or {}).get("monitor_visible_to_agent", False))


def _now_iso(at: datetime | None = None) -> str:
    return (at or timezone.now()).isoformat()


def mode_durations(history: list[dict], ended_at: datetime | None) -> dict[str, int]:
    """Seconds spent in each mode, for metrics and the audit trail."""

    totals: dict[str, int] = {}
    for index, entry in enumerate(history):
        start = datetime.fromisoformat(entry["at"])

        end = (
            datetime.fromisoformat(history[index + 1]["at"])
            if index + 1 < len(history)
            else (ended_at or timezone.now())
        )

        totals[entry["mode"]] = totals.get(entry["mode"], 0) + max(
            0, int((end - start).total_seconds())
        )

    return totals


async def _live_agent(interaction_id) -> tuple[str | None, str]:
    """The desk agent who owns the call now: (agent_id, display name)."""

    assignment = await (
        InteractionAssignment.objects.filter(
            interaction_id=interaction_id, status=InteractionAssignment.Status.ACCEPTED
        )
        .select_related("agent__membership__user")
        .order_by("-assigned_at", "-created_at")
        .afirst()
    )

    agent = assignment.agent if assignment else None
    if assignment is None or agent is None:
        return None, ""

    user = agent.membership.user if agent.membership_id else None
    name = (user.full_name or user.email) if user else "the agent"

    return str(assignment.agent_id), name


async def _session(interaction_id) -> VoiceSession | None:
    return await (
        VoiceSession.objects.filter(interaction_id=interaction_id)
        .order_by("-started_at", "-created_at")
        .afirst()
    )


async def check_intervention_scope(
    *, organisation_id, user_id, role: str, interaction: Interaction, mode: str
) -> None:
    """Whether this person may act on this conversation in this way.

    Any intervening role may listen, whisper or join. Taking over is for
    supervisors and owners. A supervisor assigned to queues may take over only from
    those; one with no queues may take over from any.
    """

    if role not in INTERVENING_ROLES:
        raise PermissionDeniedError(
            "Only a supervisor, QA reviewer or owner can intervene."
        )

    if mode != "takeover" or role == "owner":
        return
    if role != "supervisor":
        raise PermissionDeniedError("Only a supervisor or owner can take over a call.")

    queues = [
        queue_id
        async for queue_id in AgentQueueMembership.objects.filter(
            organisation_id=organisation_id,
            agent__membership__user_id=user_id,
            archived_at__isnull=True,
        ).values_list("queue_id", flat=True)
    ]
    # A supervisor with no queue memberships oversees the whole workspace.
    if queues and interaction.queue_id not in queues:
        raise PermissionDeniedError("This conversation's queue is outside your scope.")


def _serialise(row: SupervisorIntervention, *, agent_name: str = "", **extra) -> dict:
    return {
        "id": str(row.id),
        "interaction_id": str(row.interaction_id),
        "mode": row.mode,
        "mode_history": row.mode_history or [],
        "room_name": row.room_name,
        "identity": row.identity,
        "agent_name": agent_name,
        "started_at": row.created_at.isoformat() if row.created_at else None,
        "ended_at": row.ended_at.isoformat() if row.ended_at else None,
        "ended_reason": row.ended_reason,
        **extra,
    }


async def _notify(
    row: SupervisorIntervention,
    frame: str,
    *,
    agent_id: str | None,
    organisation: Organisation,
    previous: str | None = None,
) -> bool:
    """Tell the agent (subject to the Monitor policy) and the supervisor."""

    payload = {
        "intervention_id": str(row.id),
        "interaction_id": str(row.interaction_id),
        "mode": row.mode,
        "previous_mode": previous,
        "ended_reason": row.ended_reason or None,
        "supervisor_id": str(row.supervisor_id),
    }

    await publish_workspace_frame(
        organisation_id=row.organisation_id,
        frame=frame,
        payload=payload,
        user_id=row.supervisor_id,
    )

    agent_notified = False

    silent = (
        row.mode == "monitor"
        and (previous in (None, "monitor"))
        and not monitor_visible_to_agent(organisation)
    )
    if agent_id and not silent:
        await publish_workspace_frame(
            organisation_id=row.organisation_id,
            frame=frame,
            payload=payload,
            agent_id=agent_id,
        )
        agent_notified = True

    return agent_notified


async def _audit(
    row: SupervisorIntervention,
    action: str,
    *,
    actor_id: str,
    actor_type: str = "user",
    **metadata,
) -> None:
    await arecord_audit_event(
        organisation=await Organisation.objects.aget(pk=row.organisation_id),
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        resource_type="interaction",
        resource_id=str(row.interaction_id),
        metadata={"intervention_id": str(row.id), "mode": row.mode, **metadata},
    )


async def _enforce_room(
    *, plane: MediaPlane, room: str, identity: str, mode: str
) -> dict:
    if not room:
        return {"joined": False, "audience": [], "removed": []}
    try:
        return await apply_mode(
            media_for(plane), room=room, identity=identity, mode=mode
        )
    except Exception as exc:  # noqa: BLE001 - say plainly that media is not enforced
        logger.exception("Could not apply intervention mode %s in %s", mode, room)
        raise ServiceUnavailableError(
            "We couldn’t reach the call audio server, so the mode wasn’t applied."
        ) from exc


async def _enforce(row: SupervisorIntervention, plane: MediaPlane) -> dict:
    return await _enforce_room(
        plane=plane, room=row.room_name, identity=row.identity, mode=row.mode
    )


async def start_intervention(
    *, organisation_id, user_id, role: str, interaction_id, mode: str
) -> dict:
    """Let a supervisor listen to, whisper on, join or take over a live call.

    A supervisor who already has an open intervention on the call has its mode
    changed instead of getting a second one. Whispering needs a person on the call,
    since the AI agent cannot hear it.

    ``enforced`` says whether the media server accepted who may hear and speak. It
    is recorded with the audit event.
    """

    if mode not in MODES:
        raise ValidationError(f"Unknown intervention mode: {mode}.")

    interaction = await Interaction.objects.filter(
        pk=interaction_id, organisation_id=organisation_id
    ).afirst()
    if interaction is None:
        raise NotFoundError("Interaction not found.")

    await check_intervention_scope(
        organisation_id=organisation_id,
        user_id=user_id,
        role=role,
        interaction=interaction,
        mode=mode,
    )

    if interaction.status in ENDED_STATUSES or interaction.ended_at:
        raise ValidationError("This conversation has ended; there is nothing to join.")

    agent_id, agent_name = await _live_agent(interaction.id)
    if mode == "whisper" and not agent_id:
        raise ValidationError(
            "Whisper needs a person on the call. The AI agent can’t hear a whisper."
        )

    session = await _session(interaction.id)
    room_name = session.room_name if session else ""
    if not room_name:
        raise ValidationError("This conversation has no live audio to join.")

    plane = media_plane(session.media_plane if session else SELF_HOSTED)
    identity = supervisor_identity(user_id)

    # One open intervention per supervisor per call; a repeat start changes mode.
    existing = await SupervisorIntervention.objects.filter(
        interaction=interaction, supervisor_id=user_id, ended_at__isnull=True
    ).afirst()
    if existing is not None:
        changed = await change_intervention(
            organisation_id=organisation_id,
            user_id=user_id,
            role=role,
            intervention_id=existing.id,
            mode=mode,
        )

        token = (
            mint_intervention_token(
                plane=plane, room_name=room_name, identity=identity, mode=mode
            )
            if room_name
            else ""
        )
        return {**changed, "token": token, "media_url": plane.public_url}

    token = (
        mint_intervention_token(
            plane=plane, room_name=room_name, identity=identity, mode=mode
        )
        if room_name
        else ""
    )

    # Before the row: if the media server refuses, nothing is left open.
    enforced = await _enforce_room(
        plane=plane, room=room_name, identity=identity, mode=mode
    )

    row = await SupervisorIntervention.objects.acreate(
        organisation_id=organisation_id,
        interaction=interaction,
        supervisor_id=user_id,
        action=mode,
        mode=mode,
        mode_history=[{"mode": mode, "at": _now_iso()}],
        room_name=room_name,
        identity=identity,
    )

    await _start_live_transcript(plane, interaction)
    organisation = await Organisation.objects.aget(pk=organisation_id)
    notified = await _notify(
        row, "intervention.started", agent_id=agent_id, organisation=organisation
    )
    await _audit(
        row,
        "intervention.started",
        actor_id=str(user_id),
        agent_notified=notified,
        enforced=enforced,
    )

    logger.info("intervention started mode=%s interaction=%s", mode, interaction.id)

    return _serialise(
        row,
        agent_name=agent_name,
        token=token,
        media_url=plane.public_url,
        can_publish=mode != "monitor",
        enforced=enforced,
    )


async def _start_live_transcript(plane: MediaPlane, interaction: Interaction) -> None:
    """Ask the voice worker to transcribe the call for supervisors (M09).

    Skipped when an agent participant is already in the room: the AI publishes
    its own transcript, and a transcriber may already be there for another
    supervisor. The transcriber leaves by itself when no supervisor is left.
    A failure only means no live transcript; the intervention goes on.
    """

    from django.conf import settings

    session = await _session(interaction.id)
    control = plane.control()
    if session is None or not session.room_name or control is None:
        return

    try:
        participants = await media_for(plane).participants(session.room_name)
        if any(person.is_ai or person.is_scribe for person in participants):
            return

        await control.create_agent_dispatch(
            room_name=session.room_name,
            agent_name=settings.VOICE_AGENT_NAME,
            metadata={
                "mode": "transcribe",
                "organisation_id": str(interaction.organisation_id),
                "interaction_id": str(interaction.id),
                "room_name": session.room_name,
            },
        )
    except Exception:  # noqa: BLE001
        logger.warning("Live transcript unavailable for %s", interaction.id)


async def _open_row(*, organisation_id, intervention_id) -> SupervisorIntervention:
    row = await SupervisorIntervention.objects.filter(
        pk=intervention_id, organisation_id=organisation_id
    ).afirst()
    if row is None:
        raise NotFoundError("Intervention not found.")

    return row


async def change_intervention(
    *, organisation_id, user_id, role: str, intervention_id, mode: str
) -> dict:
    """Switch an open intervention to another mode.

    Only the supervisor who started it may do this. Asking for the current mode
    adds nothing to the history, but the room permissions are applied again in case
    an earlier attempt failed.
    """

    if mode not in MODES:
        raise ValidationError(f"Unknown intervention mode: {mode}.")

    row = await _open_row(
        organisation_id=organisation_id, intervention_id=intervention_id
    )
    if str(row.supervisor_id) != str(user_id):
        raise PermissionDeniedError(
            "Only the supervisor who started this intervention can change it."
        )

    if row.ended_at:
        raise ValidationError("This intervention has ended.")

    interaction = await Interaction.objects.aget(pk=row.interaction_id)
    await check_intervention_scope(
        organisation_id=organisation_id,
        user_id=user_id,
        role=role,
        interaction=interaction,
        mode=mode,
    )

    agent_id, agent_name = await _live_agent(row.interaction_id)
    if mode == "whisper" and not agent_id:
        raise ValidationError(
            "Whisper needs a person on the call. The AI agent can’t hear a whisper."
        )

    previous = row.mode
    session = await _session(row.interaction_id)
    plane = media_plane(session.media_plane if session else SELF_HOSTED)

    if previous != mode:
        row.mode = mode
        row.action = mode
        history = [*(row.mode_history or []), {"mode": mode, "at": _now_iso()}]
        row.mode_history = history  # pyright: ignore[reportAttributeAccessIssue]
        await row.asave(update_fields=["mode", "action", "mode_history", "updated_at"])

    enforced = await _enforce(row, plane)

    if previous != mode:
        organisation = await Organisation.objects.aget(pk=organisation_id)
        notified = await _notify(
            row,
            "intervention.changed",
            agent_id=agent_id,
            organisation=organisation,
            previous=previous,
        )

        await _audit(
            row,
            "intervention.changed",
            actor_id=str(user_id),
            previous_mode=previous,
            agent_notified=notified,
            enforced=enforced,
        )

    return _serialise(
        row, agent_name=agent_name, can_publish=mode != "monitor", enforced=enforced
    )


async def sync_intervention(*, organisation_id, user_id, intervention_id) -> dict:
    """Re-apply the audience after the supervisor's browser published its mic."""

    row = await _open_row(
        organisation_id=organisation_id, intervention_id=intervention_id
    )
    if str(row.supervisor_id) != str(user_id):
        raise PermissionDeniedError(
            "Only the supervisor who started this intervention can change it."
        )

    if row.ended_at:
        raise ValidationError("This intervention has ended.")

    session = await _session(row.interaction_id)
    plane = media_plane(session.media_plane if session else SELF_HOSTED)
    enforced = await _enforce(row, plane)
    _agent_id, agent_name = await _live_agent(row.interaction_id)

    return _serialise(
        row, agent_name=agent_name, can_publish=row.mode != "monitor", enforced=enforced
    )


async def _close(
    row: SupervisorIntervention, *, reason: str, actor_id: str, actor_type: str = "user"
) -> SupervisorIntervention:
    row.ended_at = timezone.now()
    row.ended_reason = reason
    await row.asave(update_fields=["ended_at", "ended_reason", "updated_at"])
    durations = mode_durations(row.mode_history or [], row.ended_at)
    session = await _session(row.interaction_id)

    if row.room_name and reason != "orphaned":
        plane = media_plane(session.media_plane if session else SELF_HOSTED)
        try:
            await media_for(plane).remove(row.room_name, row.identity)
        except Exception:  # noqa: BLE001 - the browser leaves on its own too
            logger.warning("Could not remove %s from %s", row.identity, row.room_name)

    agent_id, _ = await _live_agent(row.interaction_id)
    organisation = await Organisation.objects.aget(pk=row.organisation_id)
    notified = await _notify(
        row,
        "intervention.ended",
        agent_id=agent_id,
        organisation=organisation,
        previous=row.mode,
    )

    action = (
        "intervention.orphan_closed" if reason == "orphaned" else "intervention.ended"
    )
    await _audit(
        row,
        action,
        actor_id=actor_id,
        actor_type=actor_type,
        ended_reason=reason,
        durations=durations,
        agent_notified=notified,
    )

    logger.info("intervention ended reason=%s durations=%s", reason, durations)

    return row


async def stop_intervention(*, organisation_id, user_id, intervention_id) -> dict:
    row = await _open_row(
        organisation_id=organisation_id, intervention_id=intervention_id
    )
    if str(row.supervisor_id) != str(user_id):
        raise PermissionDeniedError(
            "Only the supervisor who started this intervention can stop it."
        )

    if row.ended_at is None:
        row = await _close(row, reason="stopped", actor_id=str(user_id))

    return _serialise(row)


async def active_interventions(*, organisation_id, interaction_id) -> list[dict]:
    rows = SupervisorIntervention.objects.filter(
        organisation_id=organisation_id,
        interaction_id=interaction_id,
        ended_at__isnull=True,
    ).order_by("created_at")
    return [_serialise(row) async for row in rows]


async def close_orphaned_interventions() -> int:
    """Close interventions whose media ended without a stop, and raise an alert."""

    now = timezone.now()
    closed = 0

    # Legacy /listen rows (no identity) were never closable; leave them alone.
    rows = (
        SupervisorIntervention.objects.filter(ended_at__isnull=True)
        .exclude(identity="")
        .select_related("interaction")
    )
    async for row in rows:
        interaction = row.interaction
        session = await _session(row.interaction_id)
        media_over = (
            interaction.status in ENDED_STATUSES
            or interaction.ended_at is not None
            or (
                session is not None
                and session.status
                in {VoiceSession.Status.ENDED, VoiceSession.Status.FAILED}
            )
            or row.created_at < now - ORPHAN_MAX_AGE
        )
        if not media_over:
            continue

        await _close(
            row, reason="orphaned", actor_id="orphan-sweep", actor_type="system"
        )

        await NotificationInboxItem.objects.acreate(
            organisation_id=row.organisation_id,
            user_id=row.supervisor_id,
            title="An intervention was closed automatically",
            body=(
                "The call ended while you were still in it, "
                "so Kora closed your intervention."
            ),
            payload={
                "kind": "intervention.orphan_closed",
                "interaction_id": str(row.interaction_id),
                "intervention_id": str(row.id),
            },
            expires_at=now + timedelta(days=7),
        )

        logger.warning(
            "intervention orphan closed id=%s interaction=%s",
            row.id,
            row.interaction_id,
        )

        closed += 1

    return closed
