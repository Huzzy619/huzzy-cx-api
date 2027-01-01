"""Where cached values live.

``RedisBackend`` talks to Redis directly and offers every data type the cache
layer uses. ``DjangoCacheBackend`` goes through Django's cache (pickled values,
Django's own key prefixing) and offers only key/value operations; it holds the
auth snapshots.

Every write takes a TTL. There is deliberately no way to store a key forever:
the cache shares its Redis with locks and presence, so nothing may be left to
an eviction policy.
"""

import fnmatch
from collections.abc import Iterable, Mapping
from typing import Any

from apps.common.cache import cache as django_cache
from apps.common.cache_layer import client

# Write ``value`` only while ``lease`` still holds our token, then drop the lease.
# An invalidation deletes the lease, so a build that raced it writes nothing.
_SET_IF_TOKEN = """
if redis.call('GET', KEYS[2]) == ARGV[1] then
  redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
  redis.call('DEL', KEYS[2])
  return 1
end
return 0
"""

# Adjust a counter only if it is already cached; a missing counter is rebuilt
# from the database on the next read instead of starting from a wrong number.
_INCR_IF_EXISTS = """
if redis.call('EXISTS', KEYS[1]) == 1 then
  return redis.call('INCRBY', KEYS[1], ARGV[1])
end
return false
"""

_SCAN_BATCH = 500


def _require_ttl(ttl: int) -> int:
    ttl = int(ttl)
    if ttl <= 0:
        raise ValueError("Every cache write needs a positive TTL.")

    return ttl


class RedisBackend:
    name = "redis"
    supports_structures = True

    # --- key/value --------------------------------------------------------

    # Values come back as bytes: the pools do not decode responses.

    def get(self, key: str) -> Any:
        return client.sync_client().get(key)

    async def aget(self, key: str) -> Any:
        return await client.async_client().get(key)

    def get_many(self, keys: list[str]) -> list[Any]:
        return list(client.sync_client().mget(keys)) if keys else []

    async def aget_many(self, keys: list[str]) -> list[Any]:
        return list(await client.async_client().mget(keys)) if keys else []

    def set(self, key: str, value: bytes, ttl: int) -> None:
        client.sync_client().set(key, value, ex=_require_ttl(ttl))

    async def aset(self, key: str, value: bytes, ttl: int) -> None:
        await client.async_client().set(key, value, ex=_require_ttl(ttl))

    def set_many(self, values: Mapping[str, bytes], ttl: int) -> None:
        ttl = _require_ttl(ttl)
        with client.sync_client().pipeline(transaction=False) as pipe:
            for key, value in values.items():
                pipe.set(key, value, ex=ttl)
            pipe.execute()

    async def aset_many(self, values: Mapping[str, bytes], ttl: int) -> None:
        ttl = _require_ttl(ttl)
        async with client.async_client().pipeline(transaction=False) as pipe:
            for key, value in values.items():
                pipe.set(key, value, ex=ttl)
            await pipe.execute()

    def add(self, key: str, value: Any, ttl: int) -> bool:
        return bool(client.sync_client().set(key, value, ex=_require_ttl(ttl), nx=True))

    async def aadd(self, key: str, value: Any, ttl: int) -> bool:
        return bool(
            await client.async_client().set(key, value, ex=_require_ttl(ttl), nx=True)
        )

    def delete(self, *keys: str) -> None:
        if keys:
            client.sync_client().unlink(*keys)

    async def adelete(self, *keys: str) -> None:
        if keys:
            await client.async_client().unlink(*keys)

    def set_if_token(
        self, key: str, value: bytes, ttl: int, lease: str, token: str
    ) -> bool:
        args = [token, value, _require_ttl(ttl)]
        return bool(client.sync_client().eval(_SET_IF_TOKEN, 2, key, lease, *args))

    async def aset_if_token(
        self, key: str, value: bytes, ttl: int, lease: str, token: str
    ) -> bool:
        args = [token, value, _require_ttl(ttl)]
        return bool(
            await client.async_client().eval(_SET_IF_TOKEN, 2, key, lease, *args)
        )

    def touch(self, key: str, ttl: int) -> bool:
        return bool(client.sync_client().expire(key, _require_ttl(ttl)))

    async def atouch(self, key: str, ttl: int) -> bool:
        return bool(await client.async_client().expire(key, _require_ttl(ttl)))

    def ttl(self, key: str) -> int:
        return client.sync_client().ttl(key)

    async def attl(self, key: str) -> int:
        return await client.async_client().ttl(key)

    # --- counters ---------------------------------------------------------

    def incr(self, key: str, delta: int, ttl: int) -> int:
        """Add ``delta``; a counter created here gets ``ttl``, others keep theirs."""

        with client.sync_client().pipeline(transaction=True) as pipe:
            pipe.incrby(key, delta)
            pipe.expire(key, _require_ttl(ttl), nx=True)
            value, _ = pipe.execute()
        return int(value)

    async def aincr(self, key: str, delta: int, ttl: int) -> int:
        async with client.async_client().pipeline(transaction=True) as pipe:
            pipe.incrby(key, delta)
            pipe.expire(key, _require_ttl(ttl), nx=True)
            value, _ = await pipe.execute()
        return int(value)

    def incr_if_exists(self, key: str, delta: int) -> int | None:
        value = client.sync_client().eval(_INCR_IF_EXISTS, 1, key, delta)
        return None if value is None else int(value)

    async def aincr_if_exists(self, key: str, delta: int) -> int | None:
        value = await client.async_client().eval(_INCR_IF_EXISTS, 1, key, delta)
        return None if value is None else int(value)

    # --- bulk removal -----------------------------------------------------

    def delete_pattern(self, pattern: str) -> int:
        redis = client.sync_client()
        removed = 0
        batch: list = []
        for key in redis.scan_iter(match=pattern, count=_SCAN_BATCH):
            batch.append(key)
            if len(batch) >= _SCAN_BATCH:
                removed += redis.unlink(*batch)
                batch = []

        if batch:
            removed += redis.unlink(*batch)

        return removed

    def keys_without_ttl(self, pattern: str, limit: int) -> list[str]:
        redis = client.sync_client()
        found: list[str] = []
        for scanned, key in enumerate(
            redis.scan_iter(match=pattern, count=_SCAN_BATCH)
        ):
            if scanned >= limit:
                break
            if redis.ttl(key) == -1:
                found.append(key.decode() if isinstance(key, bytes) else key)

        return found

    # --- structures (used by repositories through BaseCacheRepository) -----

    def sync_redis(self):
        return client.sync_client()

    def async_redis(self):
        return client.async_client()


class DjangoCacheBackend:
    """Key/value storage through ``django.core.cache`` (used for auth data).

    Django pickles values, so the auth snapshots stay plain Python objects.
    The lease write is not one atomic script: it checks the lease before and
    after writing and withdraws the value if an invalidation came in between.
    """

    name = "django"
    supports_structures = False

    def __init__(self, cache=None) -> None:
        self._cache = cache

    @property
    def cache(self) -> Any:
        return self._cache or django_cache

    def get(self, key: str) -> Any:
        return self.cache.get(key)

    async def aget(self, key: str) -> Any:
        return await self.cache.aget(key)

    def get_many(self, keys: list[str]) -> list[Any]:
        found = self.cache.get_many(keys)
        return [found.get(key) for key in keys]

    async def aget_many(self, keys: list[str]) -> list[Any]:
        found = await self.cache.aget_many(keys)
        return [found.get(key) for key in keys]

    def set(self, key: str, value: Any, ttl: int) -> None:
        self.cache.set(key, value, _require_ttl(ttl))

    async def aset(self, key: str, value: Any, ttl: int) -> None:
        await self.cache.aset(key, value, _require_ttl(ttl))

    def set_many(self, values: Mapping[str, Any], ttl: int) -> None:
        self.cache.set_many(dict(values), _require_ttl(ttl))

    async def aset_many(self, values: Mapping[str, Any], ttl: int) -> None:
        await self.cache.aset_many(dict(values), _require_ttl(ttl))

    def add(self, key: str, value: Any, ttl: int) -> bool:
        return bool(self.cache.add(key, value, _require_ttl(ttl)))

    async def aadd(self, key: str, value: Any, ttl: int) -> bool:
        return bool(await self.cache.aadd(key, value, _require_ttl(ttl)))

    def delete(self, *keys: str) -> None:
        if keys:
            self.cache.delete_many(list(keys))

    async def adelete(self, *keys: str) -> None:
        if keys:
            await self.cache.adelete_many(list(keys))

    def set_if_token(
        self, key: str, value: Any, ttl: int, lease: str, token: str
    ) -> bool:
        # No atomic script here, so check the lease again after writing: if
        # an invalidation took it in between, take our (stale) value back out.
        if self.cache.get(lease) != token:
            return False

        self.cache.set(key, value, _require_ttl(ttl))

        if self.cache.get(lease) != token:
            self.cache.delete(key)
            return False

        self.cache.delete(lease)
        return True

    async def aset_if_token(
        self, key: str, value: Any, ttl: int, lease: str, token: str
    ) -> bool:
        if await self.cache.aget(lease) != token:
            return False

        await self.cache.aset(key, value, _require_ttl(ttl))

        if await self.cache.aget(lease) != token:
            await self.cache.adelete(key)
            return False

        await self.cache.adelete(lease)
        return True

    def touch(self, key: str, ttl: int) -> bool:
        return bool(self.cache.touch(key, _require_ttl(ttl)))

    async def atouch(self, key: str, ttl: int) -> bool:
        return bool(await self.cache.atouch(key, _require_ttl(ttl)))

    def incr(self, key: str, delta: int, ttl: int) -> int:
        if self.cache.add(key, delta, _require_ttl(ttl)):
            return delta
        return int(self.cache.incr(key, delta))

    async def aincr(self, key: str, delta: int, ttl: int) -> int:
        if await self.cache.aadd(key, delta, _require_ttl(ttl)):
            return delta
        return int(await self.cache.aincr(key, delta))

    def delete_pattern(self, pattern: str) -> int:
        """Remove matching keys; works on Django's Redis and local-memory caches."""

        keys = list(self._matching(pattern))
        self.delete(*keys)
        return len(keys)

    def _matching(self, pattern: str) -> Iterable[str]:
        backend = self.cache
        raw = getattr(backend, "_cache", None)
        get_client = getattr(raw, "get_client", None)
        if get_client is not None:  # django.core.cache.backends.redis
            redis = get_client(write=True)
            full = backend.make_key(pattern)
            prefix_len = len(backend.make_key(""))
            for key in redis.scan_iter(match=full, count=_SCAN_BATCH):
                text = key.decode() if isinstance(key, bytes) else key
                yield text[prefix_len:]
        elif isinstance(raw, dict):  # LocMemCache
            full = backend.make_key(pattern)
            prefix_len = len(backend.make_key(""))
            for key in list(raw):
                if fnmatch.fnmatchcase(key, full):
                    yield key[prefix_len:]


redis_backend = RedisBackend()
django_backend = DjangoCacheBackend()
