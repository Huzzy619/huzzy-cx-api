"""Phone call legs: active calls, rejoin after a crash, and the rejoin grace (M07).

A desk agent's voice leg is a LiveKit participant named ``softphone-{agent}``.
When the phone accepts, the leg is remembered here (organisation, interaction,
device). If that participant leaves without the agent ending the call, the
customer is kept waiting for ``CALL_REJOIN_GRACE_SECONDS`` so a crashed or
killed app can rejoin with a fresh token; after that the interaction goes back
to its queue for the next agent (MOB-CALL-31, MOB-BE-44).

Web legs are not remembered, so web keeps today's behaviour.
"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass, field

from django.conf import settings
from django.utils import timezone

from apps.common.cache import cache

logger = logging.getLogger(__name__)

DESK_PREFIX = "softphone-"
# A call can run long; the leg record outlives any realistic call.
LEG_TTL_SECONDS = 6 * 3600
LIVE_STATUSES = ("active", "on_hold", "in_progress")
# LiveKit DisconnectReason names that are not a dropped phone: the app left on
# purpose, a rejoin replaced the old participant, or the server closed things.
NOT_A_DROP = frozenset(
    {
        "CLIENT_INITIATED",
        "DUPLICATE_IDENTITY",
        "PARTICIPANT_REMOVED",
        "ROOM_DELETED",
        "ROOM_CLOSED",
    }
)


def grace_seconds() -> int:
    return int(getattr(settings, "CALL_REJOIN_GRACE_SECONDS", 30))


@dataclass
class Leg:
    organisation_id: str
    agent_id: str
    interaction_id: str
    assignment_id: str
    device_session_id: str
    room_name: str
    joined_at: float = 0.0
    left_at: float = 0.0
    ended: bool = False
    extra: dict = field(default_factory=dict)


def _key(room_name: str, agent_id) -> str:
    return f"call:leg:{room_name}:{agent_id}"


def _hold_key(interaction_id) -> str:
    return f"call:hold:{interaction_id}"


async def is_on_hold(interaction_id) -> bool:
    return bool(await cache.aget(_hold_key(interaction_id)))


async def set_hold(interaction_id, on_hold: bool) -> None:
    if on_hold:
        await cache.aset(_hold_key(interaction_id), True, LEG_TTL_SECONDS)
    else:
        await cache.adelete(_hold_key(interaction_id))


def _device_key(device_session_id) -> str:
    return f"call:device:{device_session_id}"


async def get_leg(room_name: str, agent_id) -> Leg | None:
    raw = await cache.aget(_key(room_name, agent_id))
    return Leg(**raw) if isinstance(raw, dict) else None


async def _save(leg: Leg) -> None:
    await cache.aset(_key(leg.room_name, leg.agent_id), asdict(leg), LEG_TTL_SECONDS)
    await cache.aset(
        _device_key(leg.device_session_id),
        {"room_name": leg.room_name, "agent_id": leg.agent_id},
        LEG_TTL_SECONDS,
    )


async def is_phone_session(device_session_id) -> bool:
    if not device_session_id:
        return False

    from apps.identity.models import DeviceSession

    return await DeviceSession.objects.filter(
        pk=device_session_id, kind=DeviceSession.Kind.MOBILE, revoked_at__isnull=True
    ).aexists()


async def remember_leg(
    *,
    organisation_id,
    agent_id,
    interaction_id,
    assignment_id,
    room_name: str,
    device_session_id,
) -> Leg | None:
    """Called on a phone's voice accept or rejoin. Web sessions are ignored."""

    if not room_name or not await is_phone_session(device_session_id):
        return None

    previous = await get_leg(room_name, agent_id)
    leg = Leg(
        organisation_id=str(organisation_id),
        agent_id=str(agent_id),
        interaction_id=str(interaction_id),
        assignment_id=str(assignment_id),
        device_session_id=str(device_session_id),
        room_name=room_name,
        joined_at=previous.joined_at if previous else 0.0,
        left_at=previous.left_at if previous else 0.0,
    )

    await _save(leg)

    return leg


def agent_id_from_identity(identity: str) -> str | None:
    if not identity.startswith(DESK_PREFIX):
        return None
    return identity[len(DESK_PREFIX) :] or None


async def on_agent_joined(room_name: str, identity: str) -> None:
    agent_id = agent_id_from_identity(identity)
    leg = await get_leg(room_name, agent_id) if agent_id else None
    if leg is None:
        return

    leg.joined_at = time.time()
    await _save(leg)


async def on_agent_left(room_name: str, identity: str, reason: str = "") -> bool:
    """Start the grace unless the agent ended the call. Returns True if started."""

    agent_id = agent_id_from_identity(identity)
    leg = await get_leg(room_name, agent_id) if agent_id else None
    if leg is None or leg.ended or reason in NOT_A_DROP:
        return False

    leg.left_at = time.time()
    await _save(leg)

    from workers.interaction_tasks import requeue_dropped_call

    requeue_dropped_call.apply_async(
        args=[room_name, str(agent_id), leg.left_at], countdown=grace_seconds()
    )

    return True


async def mark_ended(room_name: str, agent_id) -> None:
    leg = await get_leg(room_name, agent_id)
    if leg is None:
        return

    leg.ended = True
    await _save(leg)


async def requeue_if_not_back(room_name: str, agent_id, left_at: float) -> str:
    """After the grace: still gone → close the agent's assignment and re-route."""

    from apps.interactions.models import (
        Interaction,
        InteractionAssignment,
        InteractionEvent,
    )
    from apps.routing.services import _increment_agent_calls
    from apps.routing.services.escalate import escalate_interaction, release_reservation

    leg = await get_leg(room_name, agent_id)
    if leg is None or leg.ended:
        return "ended"
    if leg.joined_at > left_at or leg.left_at > left_at:
        # Rejoined (or left again later; that departure has its own timer).
        return "rejoined"

    interaction = await Interaction.objects.filter(pk=leg.interaction_id).afirst()
    if interaction is None or interaction.status not in LIVE_STATUSES:
        return "not_live"

    assignment = await InteractionAssignment.objects.filter(
        pk=leg.assignment_id,
        agent_id=agent_id,
        status=InteractionAssignment.Status.ACCEPTED,
        ended_at__isnull=True,
    ).afirst()
    if assignment is None:
        return "not_assigned"

    assignment.ended_at = timezone.now()
    assignment.reason = "agent_disconnected"
    await assignment.asave(update_fields=["ended_at", "reason", "updated_at"])
    leg.ended = True
    await _save(leg)

    await InteractionEvent.objects.acreate(
        organisation_id=interaction.organisation_id,
        interaction=interaction,
        source=InteractionEvent.Source.AGENT,
        source_scope="call_leg",
        source_event_id=f"dropped:{assignment.id}",
        event_type="agent.disconnected",
        occurred_at=timezone.now(),
        payload={"agent_id": str(agent_id), "grace_seconds": grace_seconds()},
    )

    await release_reservation(assignment=assignment)
    await _increment_agent_calls(interaction, assignment.agent_id, delta=-1)

    await escalate_interaction(
        interaction=interaction,
        queue_id=assignment.queue_id,
        reason="agent_disconnected",
        exclude_agent_ids=frozenset({assignment.agent_id}),
    )

    logger.info("Re-queued %s after the agent's phone dropped", interaction.id)

    return "requeued"


async def active_calls(*, organisation_id, agent_id, device_session_id) -> list[dict]:
    """This phone's live call, if the app was killed mid-call (MOB-CALL-31)."""

    from apps.interactions.models import Interaction, InteractionAssignment

    pointer = (
        await cache.aget(_device_key(device_session_id)) if device_session_id else None
    )
    if not isinstance(pointer, dict) or pointer.get("agent_id") != str(agent_id):
        return []

    leg = await get_leg(pointer["room_name"], agent_id)
    if leg is None or leg.ended or leg.organisation_id != str(organisation_id):
        return []

    assignment = (
        await InteractionAssignment.objects.filter(
            pk=leg.assignment_id,
            agent_id=agent_id,
            status=InteractionAssignment.Status.ACCEPTED,
            ended_at__isnull=True,
        )
        .select_related("interaction", "interaction__customer", "queue")
        .afirst()
    )
    if assignment is None:
        return []

    interaction: Interaction = assignment.interaction
    if interaction.status not in LIVE_STATUSES:
        return []

    customer = getattr(interaction, "customer", None)
    return [
        {
            "interaction_id": str(interaction.id),
            "assignment_id": str(assignment.id),
            "room_name": leg.room_name,
            "status": interaction.status,
            "on_hold": await is_on_hold(interaction.id),
            "answered_at": assignment.assigned_at,
            "customer_label": (customer.display_name if customer else "")
            or interaction.customer_ref
            or "",
            "queue_name": assignment.queue.name if assignment.queue else "",
            "rejoin_until": (
                leg.left_at + grace_seconds() if leg.left_at > leg.joined_at else None
            ),
        }
    ]
