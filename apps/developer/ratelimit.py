"""Per-API-key fixed-window rate limiting and outcome counters.

State lives in the Django cache (Redis in every deployed environment), so the
limit is shared across API processes. Counters never contain secrets: only the
key id is logged.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache

from apps.common.exceptions import KoraError

logger = logging.getLogger(__name__)


class RateLimitedError(KoraError):
    code = "rate_limited"
    http_status = 429


@dataclass(frozen=True)
class RateLimitState:
    limit: int
    remaining: int
    reset_after_seconds: int


def rate_limit_settings() -> tuple[int, int]:
    limit = int(getattr(settings, "PUBLIC_API_RATE_LIMIT", 600))
    window = int(getattr(settings, "PUBLIC_API_RATE_WINDOW_SECONDS", 60))
    return limit, max(window, 1)


async def check_rate_limit(api_key_id: str) -> RateLimitState:
    """Count one request for ``api_key_id``; raise ``RateLimitedError`` over limit."""

    limit, window = rate_limit_settings()
    now = int(time.time())
    window_id = now // window
    reset_after = window - (now % window)
    cache_key = f"apikey:rl:{api_key_id}:{window_id}"
    await cache.aadd(cache_key, 0, timeout=window + 1)
    try:
        used = await cache.aincr(cache_key)
    except ValueError:  # key expired between add and incr
        await cache.aset(cache_key, 1, timeout=window + 1)
        used = 1
    if used > limit:
        await record_api_outcome(429, api_key_id)
        raise RateLimitedError(
            "Rate limit exceeded. Retry after the window resets.",
            retry_after=reset_after,
            limit=limit,
        )
    return RateLimitState(
        limit=limit, remaining=max(limit - used, 0), reset_after_seconds=reset_after
    )


async def record_api_outcome(status: int, api_key_id: str | None = None) -> None:
    """Count 401/429 outcomes per day and log them (key id only)."""

    day = time.strftime("%Y%m%d", time.gmtime())
    counter = f"apikey:outcome:{status}:{day}"
    await cache.aadd(counter, 0, timeout=3 * 86400)
    try:
        total = await cache.aincr(counter)
    except ValueError:
        await cache.aset(counter, 1, timeout=3 * 86400)
        total = 1
    logger.warning(
        "public_api.denied status=%s api_key_id=%s daily_total=%s",
        status,
        api_key_id or "-",
        total,
    )
