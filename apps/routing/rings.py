"""Ringing phones for voice offers (M08, calling.md §2.1).

A voice offer rings every phone where the agent is Available (the web desk gets
the offer over its socket as before). Each phone rung gets a ``RingAttempt``:

1. ``ring_voice_offer``  sends the ring: APNs VoIP to iPhones, FCM data to Android.
   An iPhone without a VoIP token (CallKit unavailable) gets a normal
   time-sensitive notification instead (MOB-CALL-52).
2. ``mark_delivered``    the phone shows the call and tells us (POST .../delivered).
3. ``on_offer_closed``   the offer was accepted, declined or expired: record how
   each ring ended and stop the others ringing.
4. ``check_delivered``   ``RING_ACK_SECONDS`` after ringing: if no phone showed the
   call and no browser has the desk open, the agent is unreachable, so the offer
   moves on to the next agent and the agent finds a notice later.

Ringing never blocks or breaks routing: failures are logged and dropped.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from apps.common import metrics
from apps.interactions.models import Interaction, InteractionAssignment
from apps.routing.models import RingAttempt

logger = logging.getLogger(__name__)

Outcome = RingAttempt.Outcome
Transport = RingAttempt.Transport

# How a ring ended, from the reason the offer closed.
OUTCOME_BY_REASON = {
    "accepted": Outcome.ANSWERED_ELSEWHERE,
    "declined": Outcome.DECLINED,
    "expired": Outcome.EXPIRED,
    "unreachable": Outcome.UNREACHABLE,
}

# Dashboard metrics (MOB-QA-41): rates by platform and app version.
rings_sent = metrics.counter("ring.sent", description="Rings sent to phones")
rings_delivered = metrics.counter(
    "ring.delivered", description="Rings the phone showed"
)
rings_ended = metrics.counter("ring.ended", description="Rings by outcome")
ring_latency = metrics.histogram(
    "ring.latency", unit="ms", description="Send to phone showing the call"
)


def _labels(ring: RingAttempt) -> dict:
    return {
        "platform": ring.platform,
        "transport": ring.transport,
        "app_version": ring.app_version,
    }


# --- 1. Ring ----------------------------------------------------------------------


async def ring_voice_offer(
    interaction: Interaction, assignment: InteractionAssignment
) -> int:
    """Ring the agent's phones. Returns how many rings went out."""

    from apps.agents.surfaces import ringable_phone_sessions
    from apps.routing.offer_push import agent_user_id
    from apps.routing.services.desk import offer_timeout_seconds

    sessions = await ringable_phone_sessions(
        organisation_id=interaction.organisation_id, agent_id=assignment.agent_id
    )
    if not sessions:
        return 0

    user_id = await agent_user_id(assignment.agent_id)
    caller = await _caller_label(interaction, assignment)
    expires_at = assignment.created_at + timedelta(seconds=offer_timeout_seconds())

    rung = 0
    for session_id in sessions:
        sent = await _ring_phone(
            interaction=interaction,
            assignment=assignment,
            user_id=user_id,
            session_id=session_id,
            caller=caller,
            expires_at=expires_at,
        )
        rung += int(sent)

    if rung:
        from workers.interaction_tasks import check_ring_delivered

        check_ring_delivered.apply_async(
            args=[str(assignment.pk)], countdown=settings.RING_ACK_SECONDS
        )

    return rung


async def _ring_phone(
    *, interaction, assignment, user_id, session_id, caller, expires_at
) -> bool:
    from apps.identity.models import DeviceSession
    from apps.notifications.services.delivery import push

    session = await DeviceSession.objects.aget(pk=session_id)
    device, transport = await _pick_device(user_id, session)
    if device is None:
        return False

    ring = await RingAttempt.objects.acreate(
        organisation_id=interaction.organisation_id,
        assignment=assignment,
        device_session=session,
        platform=session.platform,
        transport=transport,
        app_version=session.app_version,
        sent_at=timezone.now(),
    )

    if transport == Transport.ALERT:
        message = push.offer_message(
            organisation_id=interaction.organisation_id,
            assignment_id=assignment.pk,
            interaction_id=interaction.pk,
            channel=interaction.channel,
            queue_name=caller.removeprefix("Kora · "),
            expires_at=expires_at,
        )
    else:
        message = push.ring_message(
            ring_id=ring.pk,
            organisation_id=interaction.organisation_id,
            assignment_id=assignment.pk,
            interaction_id=interaction.pk,
            caller_label=caller,
            expires_at=expires_at,
        )

    result = await push.ring_device(device, message)
    if not result.sent:
        await _end(ring, Outcome.FAILED)
        return False

    rings_sent.add(1, _labels(ring))
    return True


async def _pick_device(user_id, session):
    """The push token to ring this phone with, and how."""

    from apps.notifications.models import PushDevice
    from apps.notifications.services.delivery import push

    if session.platform == "ios":
        voip = await push.live_device(
            user_id, session.pk, token_kind=PushDevice.TokenKind.APNS_VOIP
        )
        if voip is not None:
            return voip, Transport.VOIP

        # No VoIP token: CallKit is unavailable, so fall back to a notification.
        alert = await push.live_device(user_id, session.pk)
        return alert, Transport.ALERT

    return await push.live_device(user_id, session.pk), Transport.FCM


async def _caller_label(interaction, assignment) -> str:
    """What the lock screen shows: "Kora · <queue>" (MOB-CALL-11)."""

    from apps.contact_centres.models import Queue

    queue_name = ""

    if assignment.queue_id:
        queue_name = (
            await Queue.objects.filter(pk=assignment.queue_id)
            .values_list("name", flat=True)
            .afirst()
        ) or ""

    return f"Kora · {queue_name}" if queue_name else "Kora call"


# --- 2. Delivered -----------------------------------------------------------------


async def mark_delivered(*, ring_id, user_id) -> RingAttempt | None:
    """The phone showed the call. Only the agent's own phone can say so."""

    ring = await RingAttempt.objects.filter(
        pk=ring_id, device_session__user_id=user_id
    ).afirst()
    if ring is None:
        return None

    if ring.delivered_at is None:
        ring.delivered_at = timezone.now()
        await ring.asave(update_fields=["delivered_at", "updated_at"])
        rings_delivered.add(1, _labels(ring))
        ring_latency.record(ring.latency_ms or 0, _labels(ring))

    return ring


# --- 3. Offer closed --------------------------------------------------------------


async def on_offer_closed(
    assignment: InteractionAssignment, *, reason: str, answered_session=None
) -> None:
    """Record how each ring ended and stop the phones that are still ringing."""

    rings = [
        ring
        async for ring in RingAttempt.objects.filter(
            assignment_id=assignment.pk, outcome=Outcome.RINGING
        )
    ]
    if not rings:
        return

    for ring in rings:
        if answered_session and str(ring.device_session_id) == str(answered_session):
            await _end(ring, Outcome.ANSWERED)
            continue

        await _end(ring, OUTCOME_BY_REASON.get(reason, Outcome.CANCELLED))
        await _stop_ringing(ring, reason)

    await _tell_screens(
        assignment,
        organisation_id=rings[0].organisation_id,
        reason=reason,
        answered_session=answered_session,
    )


async def _end(ring: RingAttempt, outcome: str) -> None:
    ring.outcome = outcome
    ring.ended_at = timezone.now()
    await ring.asave(update_fields=["outcome", "ended_at", "updated_at"])
    rings_ended.add(1, {**_labels(ring), "outcome": outcome})


async def _stop_ringing(ring: RingAttempt, reason: str) -> None:
    """A normal FCM push ends the call screen (a VoIP push would have to show one)."""

    from apps.notifications.services.delivery import push

    user_id = await _ring_user_id(ring)
    device = await push.live_device(user_id, ring.device_session_id)
    if device is None:
        return

    if ring.transport == Transport.ALERT:
        # Replaces the notification banner (same collapse id as the offer).
        message = push.offer_closed_message(
            organisation_id=ring.organisation_id,
            assignment_id=ring.assignment_id,
            reason="accepted" if reason == "accepted" else "expired",
        )
    else:
        message = push.ring_cancelled_message(
            ring_id=ring.pk, organisation_id=ring.organisation_id, reason=reason
        )

    await push.ring_device(device, message)


async def _ring_user_id(ring: RingAttempt):
    from apps.identity.models import DeviceSession

    return (
        await DeviceSession.objects.filter(pk=ring.device_session_id)
        .values_list("user_id", flat=True)
        .afirst()
    )


async def _tell_screens(
    assignment, *, organisation_id, reason: str, answered_session
) -> None:
    """``call.ring_cancelled`` for open screens (MOB-BE-25): web can say
    "Answered on your phone" and phones in the foreground stop ringing."""

    from apps.identity.models import DeviceSession
    from apps.routing.screen_pop import publish_workspace_frame

    answered_on = None

    if answered_session:
        kind = (
            await DeviceSession.objects.filter(pk=answered_session)
            .values_list("kind", flat=True)
            .afirst()
        )
        answered_on = "phone" if kind == DeviceSession.Kind.MOBILE else "web"

    await publish_workspace_frame(
        organisation_id=organisation_id,
        agent_id=assignment.agent_id,
        frame="call.ring_cancelled",
        payload={
            "assignment_id": str(assignment.pk),
            "interaction_id": str(assignment.interaction_id),
            "reason": reason,
            "answered_on": answered_on,
        },
    )


# --- 4. No phone answered the ring ------------------------------------------------


async def check_delivered(assignment_id) -> str:
    """Runs RING_ACK_SECONDS after ringing (MOB-CALL-03). Returns what it decided."""

    from apps.agents.surfaces import live_surfaces
    from apps.routing.services import timeout_assignment

    assignment = await InteractionAssignment.objects.filter(pk=assignment_id).afirst()
    if assignment is None or assignment.status != InteractionAssignment.Status.OFFERED:
        return "closed"

    rings = RingAttempt.objects.filter(assignment_id=assignment.pk)
    if await rings.filter(delivered_at__isnull=False).aexists():
        return "delivered"

    first_ring = await rings.afirst()
    if first_ring is None:
        return "not_rung"

    organisation_id = first_ring.organisation_id
    surfaces = await live_surfaces(
        organisation_id=organisation_id, agent_id=assignment.agent_id
    )
    if any(surface.kind == "web" for surface in surfaces):
        return "web_open"

    # Stop any late ring first, then give the call to the next agent.
    await on_offer_closed(assignment, reason="unreachable")
    await timeout_assignment(assignment=assignment)
    await _leave_missed_notice(assignment, organisation_id=organisation_id)

    return "unreachable"


async def _leave_missed_notice(
    assignment: InteractionAssignment, *, organisation_id
) -> None:
    from apps.notifications.models import NotificationInboxItem
    from apps.routing.offer_push import agent_user_id

    user_id = await agent_user_id(assignment.agent_id)
    if user_id is None:
        return

    await NotificationInboxItem.objects.acreate(
        organisation_id=organisation_id,
        user_id=user_id,
        title="Missed call while unreachable",
        body=(
            "A call rang your phone but it didn't respond, so it went to another "
            "agent. Open Settings → Make sure calls ring to fix this."
        ),
        payload={
            "event_type": "ring.unreachable",
            "assignment_id": str(assignment.pk),
            "interaction_id": str(assignment.interaction_id),
        },
        expires_at=timezone.now() + timedelta(days=7),
    )
