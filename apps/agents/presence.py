"""Ephemeral agent presence.

Presence is stored in Redis with an expiring lease. An abandoned browser tab
must not leave an agent available forever, so the lease is refreshed by a
heartbeat and treated as ``offline`` once it lapses. Durable assignments and
configuration remain in PostgreSQL.
"""

import logging
import time
from dataclasses import dataclass
from enum import StrEnum

from django.conf import settings
from django.utils import timezone

from apps.common.cache import cache
from apps.common.db import atomic_core

logger = logging.getLogger(__name__)


class PresenceStatus(StrEnum):
    AVAILABLE = "available"
    BUSY = "busy"
    AWAY = "away"
    OFFLINE = "offline"
    AFTER_CALL_WORK = "after_call_work"


def _presence_key(organisation_id, agent_id) -> str:
    return f"presence:{organisation_id}:{agent_id}"


def _active_calls_key(organisation_id, agent_id) -> str:
    return f"presence:calls:{organisation_id}:{agent_id}"


def _active_calls_ttl() -> int:
    return settings.AGENT_PRESENCE_TTL_SECONDS * 60


@dataclass(frozen=True)
class PresenceRecord:
    status: PresenceStatus
    active_interactions: int


async def set_presence(
    *,
    organisation_id,
    agent_id,
    status: PresenceStatus,
    ttl_seconds: int | None = None,
) -> None:
    """Record an agent's presence with an expiring lease."""

    from apps.agents.surfaces import clear_surfaces, phone_lease_seconds

    ttl = ttl_seconds or settings.AGENT_PRESENCE_TTL_SECONDS
    key = _presence_key(organisation_id, agent_id)

    if status is PresenceStatus.OFFLINE:
        await cache.adelete(key)
        # Offline is for the person, not one device: no surface keeps ringing.
        await clear_surfaces(organisation_id=organisation_id, agent_id=agent_id)
    else:
        ttl = max(
            ttl,
            await phone_lease_seconds(
                organisation_id=organisation_id, agent_id=agent_id
            ),
        )
        await cache.aset(key, status.value, timeout=ttl)

    await _sync_routing_presence(agent_id=agent_id, status=status, ttl_seconds=ttl)

    await _record_activity(
        organisation_id=organisation_id,
        agent_id=agent_id,
        status=status,
    )

    await _tell_floor(organisation_id, agent_id)


async def _tell_floor(organisation_id, agent_id) -> None:
    """Supervisors see presence and load change live (M09). Never blocks presence."""

    from apps.routing.floor_live import publish_presence

    try:
        await publish_presence(organisation_id=organisation_id, agent_id=agent_id)
    except Exception:  # noqa: BLE001
        logger.warning("Could not publish presence for agent %s", agent_id)


async def get_presence_records(*, organisation_id, agent_ids) -> dict:
    """``{agent id: PresenceRecord}`` for many agents, read from Redis together."""

    status_keys = {id_: _presence_key(organisation_id, id_) for id_ in agent_ids}
    call_keys = {id_: _active_calls_key(organisation_id, id_) for id_ in agent_ids}
    found = await cache.aget_many([*status_keys.values(), *call_keys.values()])

    return {
        id_: PresenceRecord(
            status=_as_status(found.get(status_keys[id_])),
            active_interactions=int(found.get(call_keys[id_]) or 0),
        )
        for id_ in agent_ids
    }


async def get_presence(*, organisation_id, agent_id) -> PresenceStatus:
    return _as_status(await cache.aget(_presence_key(organisation_id, agent_id)))


def _as_status(raw) -> PresenceStatus:
    if raw is None:
        return PresenceStatus.OFFLINE
    try:
        return PresenceStatus(raw)
    except ValueError:
        return PresenceStatus.OFFLINE


async def touch_presence(
    *, organisation_id, agent_id, ttl_seconds: int | None = None
) -> None:
    """Refresh the lease without changing the current status (heartbeat)."""

    status = await get_presence(organisation_id=organisation_id, agent_id=agent_id)
    if status is PresenceStatus.OFFLINE:
        return

    from apps.agents.surfaces import phone_lease_seconds

    ttl = ttl_seconds or settings.AGENT_PRESENCE_TTL_SECONDS
    phone = await phone_lease_seconds(
        organisation_id=organisation_id, agent_id=agent_id
    )
    ttl = max(ttl, phone)
    await cache.aset(
        _presence_key(organisation_id, agent_id),
        status.value,
        timeout=ttl,
    )

    from apps.routing.locks import renew_lease, safe

    # A browser renews every few seconds, so its routing lease stays short; a
    # backgrounded phone can't, so its lease runs to the phone's TTL.
    await safe(renew_lease(agent_id, ttl_seconds=phone or min(ttl, 30)))


async def get_active_interactions(*, organisation_id, agent_id) -> int:
    return int(await cache.aget(_active_calls_key(organisation_id, agent_id)) or 0)


async def increment_active_interactions(*, organisation_id, agent_id) -> int:
    key = _active_calls_key(organisation_id, agent_id)
    await cache.aadd(key, 0, timeout=_active_calls_ttl())
    value = await cache.aincr(key)
    await cache.atouch(key, timeout=_active_calls_ttl())
    await _tell_floor(organisation_id, agent_id)

    return value


async def decrement_active_interactions(*, organisation_id, agent_id) -> int:
    key = _active_calls_key(organisation_id, agent_id)
    await cache.aadd(key, 0, timeout=_active_calls_ttl())
    value = await cache.adecr(key)
    if value < 0:
        value = 0
        await cache.aset(key, value, timeout=_active_calls_ttl())
    else:
        await cache.atouch(key, timeout=_active_calls_ttl())

    await _tell_floor(organisation_id, agent_id)
    return value


def effective_status(
    *,
    requested: PresenceStatus,
    agent_enabled: bool,
) -> PresenceStatus:
    """Compute the status the server will actually advertise.

    An agent cannot become available if their administrative profile is
    disabled, regardless of what they request.
    """

    if not agent_enabled and requested is not PresenceStatus.OFFLINE:
        return PresenceStatus.OFFLINE
    return requested


async def _queue_ids(agent_id) -> list:
    from apps.agents.models import AgentQueueMembership

    rows = AgentQueueMembership.objects.filter(agent_id=agent_id).values_list(
        "queue_id", flat=True
    )
    return [queue_id async for queue_id in rows]


async def _sync_routing_presence(*, agent_id, status, ttl_seconds) -> None:
    from apps.routing.locks import safe, write_available, write_unavailable

    queue_ids = await _queue_ids(agent_id)

    if status is PresenceStatus.AVAILABLE:
        await safe(
            write_available(
                agent_id=agent_id,
                queue_ids=queue_ids,
                idle_score=time.time(),
                ttl_seconds=ttl_seconds,
            )
        )
        return

    await safe(
        write_unavailable(
            agent_id=agent_id,
            queue_ids=queue_ids,
            state=status.value,
            ttl_seconds=ttl_seconds,
        )
    )


@atomic_core
def _record_activity(*, organisation_id, agent_id, status) -> None:
    from apps.workforce.models import AgentActivity

    now = timezone.now()
    AgentActivity.objects.filter(agent_id=agent_id, ended_at__isnull=True).update(
        ended_at=now
    )
    state = status.value
    if state not in AgentActivity.State.values:
        state = AgentActivity.State.AWAY

    AgentActivity.objects.create(
        organisation_id=organisation_id,
        agent_id=agent_id,
        state=state,
        started_at=now,
    )
