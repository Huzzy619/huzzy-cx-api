"""Shared Redis connections for the cache layer.

One sync pool per process and one async pool per event loop (an asyncio
connection belongs to the loop that opened it). Values are bytes: the cache
layer's serializers own encoding and decoding.
"""

import asyncio
import weakref

import redis
import redis.asyncio as aioredis
from django.conf import settings

from config.redis import redis_url

_sync_pool: redis.ConnectionPool | None = None
_async_pools: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, aioredis.ConnectionPool
] = weakref.WeakKeyDictionary()


def _pool_options() -> dict:
    # Reads are held to a tight budget; opening a connection happens once per
    # pooled connection and may take longer under a burst.
    return {
        "socket_timeout": settings.CACHE_SOCKET_TIMEOUT,
        "socket_connect_timeout": settings.CACHE_CONNECT_TIMEOUT,
    }


def sync_client() -> redis.Redis:
    global _sync_pool

    if _sync_pool is None:
        _sync_pool = redis.ConnectionPool.from_url(
            redis_url("cache"), **_pool_options()
        )

    return redis.Redis(connection_pool=_sync_pool)


def async_client() -> aioredis.Redis:
    loop = asyncio.get_running_loop()
    pool = _async_pools.get(loop)
    if pool is None:
        pool = aioredis.ConnectionPool.from_url(redis_url("cache"), **_pool_options())
        _async_pools[loop] = pool

    return aioredis.Redis(connection_pool=pool)


def reset_pools() -> None:
    """Forget every pool, e.g. after the Redis URL changes in a test."""

    global _sync_pool
    _sync_pool = None
    _async_pools.clear()
