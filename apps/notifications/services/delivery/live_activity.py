"""Queue breach Live Activities on supervisors' iPhones (M12, MOB-BE-34).

Run by beat every few seconds (``sync_queue_activities``):

1. Every running activity: end it when its queue recovers or after eight hours;
   otherwise send the new numbers if they changed (at most every 30 s).
2. Every breaching queue: start an activity on each opted-in supervisor's
   iPhone that has none for it yet, unless one ended for that queue recently.

Payloads carry aggregate numbers and the queue's name only, never a customer.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta

from django.utils import timezone

from apps.common.cache import cache
from apps.notifications.messaging.exceptions import InvalidPushToken, ProviderError
from apps.notifications.messaging.push.handlers import apns_live_activity
from apps.notifications.models import (
    NotificationPreference,
    PushDevice,
    QueueLiveActivity,
)

logger = logging.getLogger(__name__)

ATTRIBUTES_TYPE = "QueueActivityAttributes"
MAX_AGE = timedelta(hours=8)
MIN_UPDATE_SECONDS = 30
# Content older than this shows as stale on the phone (no update arrived).
STALE_SECONDS = 5 * 60
# A recovered queue's activity stays visible this long, saying it recovered.
DISMISS_AFTER_SECONDS = 2 * 60
# After an activity ends, that queue starts no new one on that phone for this long.
RESTART_COOLDOWN_SECONDS = 10 * 60


# --- Payloads (pure) --------------------------------------------------------------


def content_state(row: dict, *, breaching: bool) -> dict:
    """The numbers on the lock screen. Aggregates only."""

    return {
        "waiting": row["waiting"],
        "oldestWaitSeconds": row["oldest_wait_seconds"],
        "targetWaitSeconds": row["target_wait_seconds"],
        "serviceLevel": row["service_level"],
        "breaching": breaching,
    }


def start_payload(activity_id: str, queue_name: str, state: dict, now: int) -> dict:
    return {
        "aps": {
            "timestamp": now,
            "event": "start",
            "content-state": state,
            "attributes-type": ATTRIBUTES_TYPE,
            "attributes": {"activityId": activity_id, "queueName": queue_name},
            "alert": {
                "title": f"{queue_name} is past its wait target",
                "body": "Waiting and in-target figures stay here until it recovers.",
            },
            "stale-date": now + STALE_SECONDS,
        }
    }


def update_payload(state: dict, now: int) -> dict:
    return {
        "aps": {
            "timestamp": now,
            "event": "update",
            "content-state": state,
            "stale-date": now + STALE_SECONDS,
        }
    }


def end_payload(state: dict, now: int, *, dismiss_after: int) -> dict:
    return {
        "aps": {
            "timestamp": now,
            "event": "end",
            "content-state": state,
            "dismissal-date": now + dismiss_after,
        }
    }


def end_reason(
    row: dict | None, started_at, now, *, unwanted: str | None = None
) -> str | None:
    """Why a running activity should end now, or None to keep it. ``unwanted`` is
    "signed_out" or "opted_out" when the person no longer wants it on that phone."""

    from apps.routing.services.floor import is_breaching

    if unwanted:
        return unwanted
    if row is None:
        return "queue_gone"
    if not is_breaching(row):
        return "recovered"
    if now - started_at >= MAX_AGE:
        return "timeout"

    return None


# --- Sending ----------------------------------------------------------------------


async def _push(token: str, app_environment: str, body: dict, priority: int) -> bool:
    handler = apns_live_activity.get_handler()

    try:
        await asyncio.to_thread(
            handler.send,
            token=token,
            app_environment=app_environment,
            body=body,
            priority=priority,
        )
    except InvalidPushToken:
        return False
    except ProviderError:
        logger.warning("live activity push failed event=%s", body["aps"]["event"])
        return False

    return True


async def _end(activity, reason: str, state: dict) -> None:
    now = timezone.now()

    if activity.update_token:
        dismiss = DISMISS_AFTER_SECONDS if reason == "recovered" else 0
        await _push(
            activity.update_token,
            activity.device.app_environment,
            end_payload(state, int(now.timestamp()), dismiss_after=dismiss),
            apns_live_activity.URGENT,
        )

    activity.status = QueueLiveActivity.Status.ENDED
    activity.ended_at = now
    activity.end_reason = reason
    activity.last_state = state
    await activity.asave(
        update_fields=["status", "ended_at", "end_reason", "last_state", "updated_at"]
    )

    cache.set(
        _cooldown_key(activity.device_id, activity.queue_id),
        1,
        RESTART_COOLDOWN_SECONDS,
    )

    logger.info("live activity ended queue=%s reason=%s", activity.queue_id, reason)


async def dismiss(activity) -> None:
    """The person swiped it away: stop, and don't restart it for this breach."""

    if activity.status != QueueLiveActivity.Status.ACTIVE:
        return

    activity.status = QueueLiveActivity.Status.ENDED
    activity.ended_at = timezone.now()
    activity.end_reason = "dismissed"
    await activity.asave(
        update_fields=["status", "ended_at", "end_reason", "updated_at"]
    )

    cache.set(
        _cooldown_key(activity.device_id, activity.queue_id),
        1,
        RESTART_COOLDOWN_SECONDS,
    )


def _cooldown_key(device_id, queue_id) -> str:
    return f"la:queue:{device_id}:{queue_id}"


async def _refresh(activity, row: dict) -> bool:
    """Send new numbers if they changed and the last push is old enough."""

    state = content_state(row, breaching=True)
    now = timezone.now()
    recent = (
        activity.last_pushed_at
        and (now - activity.last_pushed_at).total_seconds() < MIN_UPDATE_SECONDS
    )
    if not activity.update_token or state == activity.last_state or recent:
        return False

    await _push(
        activity.update_token,
        activity.device.app_environment,
        update_payload(state, int(now.timestamp())),
        apns_live_activity.QUIET,
    )

    activity.last_state = state
    activity.last_pushed_at = now
    await activity.asave(update_fields=["last_state", "last_pushed_at", "updated_at"])

    return True


async def _start(device, queue, row: dict) -> QueueLiveActivity | None:
    if not cache.add(_cooldown_key(device.id, queue.id), 1, RESTART_COOLDOWN_SECONDS):
        return None

    state = content_state(row, breaching=True)
    activity = await QueueLiveActivity.objects.acreate(
        organisation_id=queue.organisation_id,
        user_id=device.user_id,
        device=device,
        queue=queue,
        last_state=state,
        last_pushed_at=timezone.now(),
    )

    sent = await _push(
        device.token,
        device.app_environment,
        start_payload(str(activity.id), queue.name, state, int(time.time())),
        apns_live_activity.URGENT,
    )
    if not sent:
        activity.status = QueueLiveActivity.Status.ENDED
        activity.ended_at = timezone.now()
        activity.end_reason = "start_failed"
        await activity.asave(
            update_fields=["status", "ended_at", "end_reason", "updated_at"]
        )

        return None

    logger.info("live activity started queue=%s", queue.id)
    return activity


async def _start_devices(queue) -> list[PushDevice]:
    """Opted-in supervisors of the queue, their iPhones' push-to-start tokens."""

    from apps.routing.floor_live import _supervisors_of

    users = await _supervisors_of(queue)
    opted = {
        user_id
        async for user_id in NotificationPreference.objects.filter(
            organisation_id=queue.organisation_id,
            user_id__in=users,
            queue_live_activity=True,
            push_opt_out=False,
        ).values_list("user_id", flat=True)
    }

    return [device async for device in _usable_devices().filter(user_id__in=opted)]


def _usable_devices():
    """iPhones that can start an activity: registered, signed in, this environment."""

    from apps.notifications.services.delivery.push import app_environment

    return PushDevice.objects.filter(
        token_kind=PushDevice.TokenKind.LIVE_ACTIVITY,
        platform=PushDevice.Platform.IOS,
        enabled=True,
        app_environment=app_environment(),
        device_session__revoked_at__isnull=True,
    )


async def _unwanted(activity) -> str | None:
    """ "signed_out" if the phone is signed out, "opted_out" if its owner turned
    these off, else None."""

    if not await _usable_devices().filter(pk=activity.device_id).aexists():
        return "signed_out"

    wanted = await NotificationPreference.objects.filter(
        organisation_id=activity.organisation_id,
        user_id=activity.user_id,
        queue_live_activity=True,
        push_opt_out=False,
    ).aexists()
    return None if wanted else "opted_out"


async def sync_queue_activities() -> dict:
    """Bring the iPhone queue cards in line with the queues.

    First it updates or ends the cards that are showing, then starts new ones for
    queues past their waiting limit. Each queue is measured once per run.
    """

    from apps.contact_centres.models import Queue
    from apps.interactions.models import InteractionAssignment
    from apps.routing.services.floor import is_breaching, queue_row

    counts = {"started": 0, "updated": 0, "ended": 0}
    rows: dict = {}

    async def row_for(queue) -> dict:
        if queue.id not in rows:
            rows[queue.id] = await queue_row(queue)
        return rows[queue.id]

    now = timezone.now()
    async for activity in QueueLiveActivity.objects.filter(
        status=QueueLiveActivity.Status.ACTIVE
    ).select_related("queue", "device"):
        queue = activity.queue
        row = await row_for(queue) if queue.is_active else None
        unwanted = await _unwanted(activity)
        reason = end_reason(row, activity.created_at, now, unwanted=unwanted)
        if reason:
            final = content_state(row, breaching=False) if row else activity.last_state
            await _end(activity, reason, final)
            counts["ended"] += 1
        elif row and await _refresh(activity, row):
            counts["updated"] += 1

    # Starting needs a phone that can start one, and a queue with someone waiting.
    if not await _usable_devices().aexists():
        return counts

    waiting = InteractionAssignment.objects.filter(
        status=InteractionAssignment.Status.OFFERED, queue__isnull=False
    ).values_list("queue_id", flat=True)
    async for queue in Queue.objects.filter(
        id__in=waiting, is_active=True, max_wait_seconds__gt=0
    ).distinct():
        row = await row_for(queue)
        if not is_breaching(row):
            continue

        running = {
            device_id
            async for device_id in QueueLiveActivity.objects.filter(
                queue=queue, status=QueueLiveActivity.Status.ACTIVE
            ).values_list("device_id", flat=True)
        }
        for device in await _start_devices(queue):
            if device.id not in running and await _start(device, queue, row):
                counts["started"] += 1

    return counts
