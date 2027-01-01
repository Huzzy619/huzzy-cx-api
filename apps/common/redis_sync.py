"""Shared synchronous Redis client for small best-effort keys (frame buffer,
idempotency). One thread-safe pool per process; usable from sync code, from
``async_to_sync`` handlers and from async code via ``asyncio.to_thread``."""

import redis

from config.redis import redis_url

_pool: redis.ConnectionPool | None = None


def client() -> redis.Redis:
    global _pool

    if _pool is None:
        _pool = redis.ConnectionPool.from_url(
            redis_url("state"), decode_responses=True, socket_timeout=0.5
        )

    return redis.Redis(connection_pool=_pool)
