"""Limits on Ask Kora runs, kept in the shared cache (Redis when deployed).

- Message rate limits per user and per organisation (ASK-QA-40).
- One active run per thread (ASK-ARCH-11): a second run gets 409.
- A stop flag per thread, so a stop that reaches any API process ends the
  run in the process that holds it.
"""

import time
from dataclasses import dataclass

from django.conf import settings

from apps.common.cache import cache

# A run never outlives this; the per-thread lock expires with it.
RUN_LOCK_SECONDS = 150
STOP_FLAG_SECONDS = 60


@dataclass(frozen=True)
class LimitHit:
    """A rate limit the request went over."""

    detail: str
    retry_after: int


async def _count(key: str, window: int) -> int:
    """Count one hit in the fixed window ``key`` and return the total."""

    await cache.aadd(key, 0, timeout=window + 1)
    try:
        return await cache.aincr(key)
    except ValueError:  # expired between add and incr
        await cache.aset(key, 1, timeout=window + 1)
        return 1


async def count_message(user_id: str, organisation_id: str) -> LimitHit | None:
    """Count one user message; return the limit it broke, if any."""

    now = int(time.time())

    windows = (
        (
            f"assistant:rl:user:{user_id}:10m",
            600,
            settings.ASSISTANT_USER_MESSAGES_PER_10_MIN,
            "You've sent a lot of messages. Try again in a few minutes.",
        ),
        (
            f"assistant:rl:user:{user_id}:day",
            86400,
            settings.ASSISTANT_USER_MESSAGES_PER_DAY,
            "You've reached today's Ask Kora message limit.",
        ),
        (
            f"assistant:rl:org:{organisation_id}:day",
            86400,
            settings.ASSISTANT_ORG_MESSAGES_PER_DAY,
            "Your organisation has reached today's Ask Kora message limit.",
        ),
    )

    for prefix, window, limit, detail in windows:
        if limit and await _count(f"{prefix}:{now // window}", window) > limit:
            return LimitHit(detail=detail, retry_after=window - now % window)

    return None


def _run_key(thread_id: str) -> str:
    return f"assistant:run:{thread_id}"


async def claim_thread_run(thread_id: str, run_id: str) -> bool:
    """Mark ``thread_id`` busy with ``run_id``; False if another run holds it."""

    return await cache.aadd(_run_key(thread_id), run_id, timeout=RUN_LOCK_SECONDS)


async def release_thread_run(thread_id: str, run_id: str) -> None:
    if await cache.aget(_run_key(thread_id)) == run_id:
        await cache.adelete(_run_key(thread_id))


def _stop_key(thread_id: str) -> str:
    return f"assistant:stop:{thread_id}"


async def request_stop(thread_id: str) -> None:
    await cache.aset(_stop_key(thread_id), True, timeout=STOP_FLAG_SECONDS)


async def stop_requested(thread_id: str) -> bool:
    return bool(await cache.aget(_stop_key(thread_id)))


async def clear_stop(thread_id: str) -> None:
    await cache.adelete(_stop_key(thread_id))
