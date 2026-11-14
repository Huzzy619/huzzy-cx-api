"""Atomic voice-capacity locks.

Django's cache cannot branch inside a transaction. These scripts run on the
Redis at ``REDIS_URL``, which tests already point at the container. Every
call here is network I/O, so none of it may run inside a DB transaction.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from pathlib import Path

import redis.asyncio as aioredis
from django.conf import settings

logger = logging.getLogger(__name__)

_SCRIPTS = Path(__file__).resolve().parent / "scripts"
RESERVE_SCRIPT = (_SCRIPTS / "reserve_agent.lua").read_text(encoding="utf-8")
UNLOCK_SCRIPT = (_SCRIPTS / "unlock_agent.lua").read_text(encoding="utf-8")

LOCK_TTL_SECONDS = 120


def presence_key(agent_id) -> str:
    return f"presence:agent:{agent_id}"


def queue_key(queue_id) -> str:
    return f"queue:{queue_id}:available"


def lock_key(agent_id) -> str:
    return f"agent:{agent_id}:voice_lock"


@asynccontextmanager
async def redis_client() -> AsyncIterator[aioredis.Redis]:
    client = aioredis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


async def reserve_agent(
    *,
    agent_id,
    queue_id,
    interaction_id,
    lock_ttl: int = LOCK_TTL_SECONDS,
) -> tuple[bool, str]:
    """Return whether this call won the agent's voice slot."""

    async with redis_client() as client:
        result = await client.eval(
            RESERVE_SCRIPT,
            3,
            presence_key(agent_id),
            queue_key(queue_id),
            lock_key(agent_id),
            str(agent_id),
            str(interaction_id),
            str(lock_ttl),
        )
    ok = int(result[0]) == 1
    reason = str(result[1])
    return ok, reason


async def unlock_agent(
    *, agent_id, queue_id, interaction_id, idle_score: float
) -> bool:
    async with redis_client() as client:
        result = await client.eval(
            UNLOCK_SCRIPT,
            3,
            presence_key(agent_id),
            queue_key(queue_id),
            lock_key(agent_id),
            str(agent_id),
            str(interaction_id),
            str(idle_score),
        )
    return int(result) == 1


async def lock_holder(agent_id) -> str | None:
    async with redis_client() as client:
        value = await client.get(lock_key(agent_id))
    return str(value) if value else None


async def write_available(
    *, agent_id, queue_ids, idle_score: float, ttl_seconds: int
) -> None:
    async with redis_client() as client:
        await client.hset(
            presence_key(agent_id),
            mapping={"state": "available", "updated_at": str(idle_score)},
        )
        await client.expire(presence_key(agent_id), ttl_seconds)
        for queue_id in queue_ids:
            await client.zadd(queue_key(queue_id), {str(agent_id): idle_score})


async def write_unavailable(
    *, agent_id, queue_ids, state: str, ttl_seconds: int
) -> None:
    async with redis_client() as client:
        if state == "offline":
            await client.delete(presence_key(agent_id))
        else:
            await client.hset(presence_key(agent_id), mapping={"state": state})
            await client.expire(presence_key(agent_id), ttl_seconds)
        for queue_id in queue_ids:
            await client.zrem(queue_key(queue_id), str(agent_id))


async def renew_lease(agent_id, *, ttl_seconds: int = 30) -> None:
    async with redis_client() as client:
        await client.expire(presence_key(agent_id), ttl_seconds)


async def ranked_available(queue_id) -> list[str]:
    async with redis_client() as client:
        members = await client.zrange(queue_key(queue_id), 0, -1)
    return [str(member) for member in members]


async def safe(call: Awaitable[object]) -> None:
    try:
        await call
    except Exception:
        logger.exception("Redis presence sync failed")
