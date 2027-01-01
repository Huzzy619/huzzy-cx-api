"""Fixed-window counters and cooldowns on the Django cache (Redis in prod)."""

from apps.common.cache import cache
from apps.common.exceptions import RateLimitedError


async def hit(key: str, *, limit: int, window: int) -> int:
    """Count one attempt in the window. Raises once ``limit`` is exceeded."""

    full_key = f"throttle:{key}"
    await cache.aadd(full_key, 0, timeout=window)

    try:
        count = await cache.aincr(full_key)
    except ValueError:
        await cache.aset(full_key, 1, timeout=window)
        count = 1

    if count > limit:
        raise RateLimitedError(
            "Too many attempts. Try again later.", retry_after=window
        )

    return count


async def cooldown(key: str, *, seconds: int) -> None:
    """Allow one call per ``seconds``."""

    if seconds <= 0:
        return
    if not await cache.aadd(f"cooldown:{key}", 1, timeout=seconds):
        raise RateLimitedError(
            "Please wait before requesting another code.", retry_after=seconds
        )


async def undo(key: str) -> None:
    """Take back one counted attempt."""

    try:
        await cache.adecr(f"throttle:{key}")
    except ValueError:
        # The window ended in between, so there is nothing to take back.
        return


async def reset(key: str) -> None:
    await cache.adelete(f"throttle:{key}")
