"""``BaseCacheRepository``: the cache's counterpart to ``BaseRepository``.

A concrete repository names what it caches and for how long:

    class MembersCache(BaseCacheRepository[list[MemberOut]]):
        domain = "members"
        scope = Scope.ORG
        schema = list[MemberOut]
        ttl = 600
        generation = "members"      # a collection: invalidate with one INCR

    members_cache = MembersCache()

    members = await members_cache.aget_or_build(
        lambda: build_members(org_id), scope_id=org_id, ident={"page": 2}
    )

and services call it with the database read as the builder. The repository
hides keys, serialisation, TTLs, stampede control and Redis failures:

- Every write has a TTL (``ttl`` with ±``jitter``); nothing is stored forever.
- ``get_or_build`` reads through. On a miss one caller takes a short lease and
  builds; the others wait briefly for its value. The value is only written if
  the lease is still held, so an invalidation during the build wins.
- Hot values are rebuilt a little before they expire (probabilistic early
  refresh), by one caller, so readers rarely see a miss at all.
- A builder returning ``None`` is cached as "not found" for ``negative_ttl``.
- If Redis errors or times out, the read is a miss and the write is skipped:
  the database answers. A circuit breaker stops trying for a few seconds after
  repeated failures. ``CACHE_LAYER_ENABLED = False`` bypasses the cache.

Every operation has a sync and an ``a``-prefixed async form. Use the async
form in async code; the sync form is for signals, Celery and management code.
"""

import asyncio
import inspect
import math
import random
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from contextlib import asynccontextmanager, contextmanager
from typing import Any

from django.conf import settings

from apps.common.cache_layer import keys, metrics
from apps.common.cache_layer.backends import RedisBackend, redis_backend
from apps.common.cache_layer.invalidation import run_now_and_after_commit
from apps.common.cache_layer.keys import Scope
from apps.common.cache_layer.serializers import (
    Envelope,
    JsonSerializer,
    PassthroughSerializer,
)

# Generation counters outlive every value keyed by them.
GENERATION_TTL = 7 * 24 * 3600

_LEASE_POLL_SECONDS = 0.025
_UNAVAILABLE = object()  # Redis failed: build without waiting or writing

Builder = Callable[[], Any]


class CacheUnavailable(Exception):
    """Raised inside the repository when Redis is skipped or failing."""


class BaseCacheRepository[T]:
    domain: str
    scope: Scope = Scope.GLOBAL
    schema: Any = None
    ttl: int | None = None  # None: settings.CACHE_DEFAULT_TTL
    negative_ttl: int = 30
    jitter: float = 0.1
    generation: str | None = None  # collection name, for generation invalidation
    backend: Any = redis_backend
    early_refresh_beta: float = 1.0
    lease_seconds: int = 3
    lease_wait_seconds: float = 0.15

    def __init__(self) -> None:
        if not getattr(self, "domain", None):
            raise TypeError(f"{type(self).__name__} must set a domain.")
        if isinstance(self.backend, RedisBackend):
            self.serializer: Any = JsonSerializer(self.schema)
        else:
            self.serializer = PassthroughSerializer()

    # ------------------------------------------------------------------ keys

    def key(
        self,
        ident: object = None,
        *,
        scope_id: object = None,
        generation: int | None = None,
    ) -> str:
        return keys.build_key(
            scope=self.scope,
            domain=self.domain,
            scope_id=scope_id,
            ident=ident,
            generation=generation,
        )

    def _generation_key(self, scope_id: object) -> str:
        assert self.generation is not None
        return keys.generation_key(
            scope=self.scope, collection=self.generation, scope_id=scope_id
        )

    def _entry_key(self, ident: object, scope_id: object) -> str:
        if self.generation is None:
            return self.key(ident, scope_id=scope_id)
        return self.key(
            ident, scope_id=scope_id, generation=self.current_generation(scope_id)
        )

    async def _aentry_key(self, ident: object, scope_id: object) -> str:
        if self.generation is None:
            return self.key(ident, scope_id=scope_id)

        generation = await self.acurrent_generation(scope_id)
        return self.key(ident, scope_id=scope_id, generation=generation)

    def _ttl(self, ttl: int | None = None) -> int:
        base = ttl if ttl is not None else (self.ttl or settings.CACHE_DEFAULT_TTL)
        spread = base * self.jitter
        return max(1, round(base + random.uniform(-spread, spread)))

    # ------------------------------------------------------------ guarding

    def _usable(self) -> bool:
        return settings.CACHE_LAYER_ENABLED and metrics.breaker.allows()

    def _guard(self, operation: Callable[[], Any], default: Any = None) -> Any:
        if not self._usable():
            return default

        try:
            result = operation()
        except Exception as error:  # noqa: BLE001 - the cache must never fail a request
            metrics.breaker.failed(self.domain, error)
            return default

        metrics.breaker.succeeded()
        return result

    async def _aguard(
        self, operation: Callable[[], Awaitable[Any]], default: Any = None
    ) -> Any:
        if not self._usable():
            return default

        try:
            result = await operation()
        except Exception as error:  # noqa: BLE001 - the cache must never fail a request
            metrics.breaker.failed(self.domain, error)
            return default

        metrics.breaker.succeeded()
        return result

    # ----------------------------------------------------------- generations

    def current_generation(self, scope_id: object = None) -> int:
        gen_key = self._generation_key(scope_id)
        backend = self.backend

        def read() -> int:
            value = backend.get(gen_key)
            if value is None:
                backend.add(gen_key, _fresh_generation(), GENERATION_TTL)
                value = backend.get(gen_key)

            return int(value)

        return self._guard(read, default=_fresh_generation())

    async def acurrent_generation(self, scope_id: object = None) -> int:
        gen_key = self._generation_key(scope_id)
        backend = self.backend

        async def read() -> int:
            value = await backend.aget(gen_key)
            if value is None:
                await backend.aadd(gen_key, _fresh_generation(), GENERATION_TTL)
                value = await backend.aget(gen_key)

            return int(value)

        return await self._aguard(read, default=_fresh_generation())

    def bump_generation(self, scope_id: object = None) -> None:
        """Retire every entry of the collection at once; they expire unread."""

        gen_key = self._generation_key(scope_id)
        self._guard(lambda: self._bump(gen_key))

    async def abump_generation(self, scope_id: object = None) -> None:
        gen_key = self._generation_key(scope_id)
        await self._aguard(lambda: self._abump(gen_key))

    def _bump(self, gen_key: str) -> None:
        # A missing counter restarts from the clock, never from a number that
        # old entries might still carry.
        if not self.backend.add(gen_key, _fresh_generation(), GENERATION_TTL):
            self.backend.incr(gen_key, 1, GENERATION_TTL)
            self.backend.touch(gen_key, GENERATION_TTL)

    async def _abump(self, gen_key: str) -> None:
        if not await self.backend.aadd(gen_key, _fresh_generation(), GENERATION_TTL):
            await self.backend.aincr(gen_key, 1, GENERATION_TTL)
            await self.backend.atouch(gen_key, GENERATION_TTL)

    # ------------------------------------------------------------ key/value

    def get(self, ident: object = None, *, scope_id: object = None) -> T | None:
        envelope = self._read(self._entry_key(ident, scope_id))
        return None if envelope is None else envelope.value

    async def aget(self, ident: object = None, *, scope_id: object = None) -> T | None:
        envelope = await self._aread(await self._aentry_key(ident, scope_id))
        return None if envelope is None else envelope.value

    def set(
        self,
        value: T,
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> None:
        key = self._entry_key(ident, scope_id)
        ttl = self._ttl(ttl)
        raw = self.serializer.dumps(_envelope(value, ttl))
        self._guard(lambda: self.backend.set(key, raw, ttl))

    async def aset(
        self,
        value: T,
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> None:
        key = await self._aentry_key(ident, scope_id)
        ttl = self._ttl(ttl)
        raw = self.serializer.dumps(_envelope(value, ttl))
        await self._aguard(lambda: self.backend.aset(key, raw, ttl))

    def add(
        self,
        value: Any,
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> bool:
        """Store a bare marker only if the key is free; True when we stored it.

        For "once per window" logic (throttled writes, coalescing). If Redis is
        unavailable this answers True, so the guarded work still happens.
        """

        key = self.key(ident, scope_id=scope_id)
        return bool(
            self._guard(
                lambda: self.backend.add(key, value, self._ttl(ttl)), default=True
            )
        )

    async def aadd(
        self,
        value: Any,
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> bool:
        key = self.key(ident, scope_id=scope_id)
        return bool(
            await self._aguard(
                lambda: self.backend.aadd(key, value, self._ttl(ttl)), default=True
            )
        )

    def get_many(
        self, idents: Iterable[object], *, scope_id: object = None
    ) -> dict[Any, T]:
        """Cached values for the given idents; idents that missed are left out."""

        idents = list(idents)
        entry_keys = [self._entry_key(ident, scope_id) for ident in idents]
        raws = self._guard(lambda: self.backend.get_many(entry_keys), default=[])

        return self._found(idents, raws)

    async def aget_many(
        self, idents: Iterable[object], *, scope_id: object = None
    ) -> dict[Any, T]:
        idents = list(idents)
        entry_keys = [await self._aentry_key(ident, scope_id) for ident in idents]
        raws = await self._aguard(
            lambda: self.backend.aget_many(entry_keys), default=[]
        )

        return self._found(idents, raws)

    def _found(self, idents: list, raws: list) -> dict:
        found = {}
        for ident, raw in zip(idents, raws, strict=False):
            envelope = self._decode(raw)
            if envelope is not None and not envelope.missing:
                found[ident] = envelope.value

        return found

    def set_many(
        self,
        values: Mapping[Any, T],
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> None:
        ttl = self._ttl(ttl)
        encoded = {
            self._entry_key(ident, scope_id): self.serializer.dumps(
                _envelope(value, ttl)
            )
            for ident, value in values.items()
        }

        self._guard(lambda: self.backend.set_many(encoded, ttl))

    async def aset_many(
        self,
        values: Mapping[Any, T],
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> None:
        ttl = self._ttl(ttl)
        encoded = {
            await self._aentry_key(ident, scope_id): self.serializer.dumps(
                _envelope(value, ttl)
            )
            for ident, value in values.items()
        }

        await self._aguard(lambda: self.backend.aset_many(encoded, ttl))

    def delete(self, ident: object = None, *, scope_id: object = None) -> None:
        key = self._entry_key(ident, scope_id)
        self._guard(lambda: self.backend.delete(key, keys.lease_key(key)))

    async def adelete(self, ident: object = None, *, scope_id: object = None) -> None:
        key = await self._aentry_key(ident, scope_id)
        await self._aguard(lambda: self.backend.adelete(key, keys.lease_key(key)))

    def touch(
        self, ident: object = None, *, scope_id: object = None, ttl: int | None = None
    ) -> bool:
        key = self._entry_key(ident, scope_id)
        return bool(
            self._guard(lambda: self.backend.touch(key, self._ttl(ttl)), default=False)
        )

    def remaining_ttl(
        self, ident: object = None, *, scope_id: object = None
    ) -> int | None:
        """Seconds left on an entry (Redis backend only), or None when unknown."""

        key = self._entry_key(ident, scope_id)
        return self._guard(lambda: self.backend.ttl(key))

    # -------------------------------------------------------- invalidation

    def invalidate(self, ident: object = None, *, scope_id: object = None) -> None:
        """Forget an entry (or, for a collection, every entry) after a change.

        Runs now and again once the surrounding transaction commits: the first
        pass keeps reads inside the transaction honest, the second removes
        anything rebuilt from the old rows in between. Safe from signals.
        """

        def forget() -> None:
            if self.generation is not None and ident is None:
                self.bump_generation(scope_id)
            else:
                self.delete(ident, scope_id=scope_id)

        run_now_and_after_commit(forget)

    async def ainvalidate(
        self, ident: object = None, *, scope_id: object = None
    ) -> None:
        """Async code runs outside ``atomic`` blocks, so forget right away."""

        if self.generation is not None and ident is None:
            await self.abump_generation(scope_id)
        else:
            await self.adelete(ident, scope_id=scope_id)

    # ---------------------------------------------------------- read-through

    def get_or_build(
        self,
        builder: Builder,
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> T:
        """Return the cached value, building it at most once at a time.

        One process takes a lease and builds while the others wait for it. If the wait
        runs out they build their own copy, so a stuck builder cannot block everyone.

        A value close to expiry is rebuilt early by a single caller while the others
        keep using it, which avoids a rush when it expires. If the cache itself is
        down, the value is just built.
        """

        if not self._usable():
            return self._produce(builder)

        key = self._entry_key(ident, scope_id)
        envelope = self._read(key)
        if envelope is not None:
            if not self._refresh_early(envelope):
                metrics.lookup(self.domain, "negative" if envelope.missing else "hit")
                return envelope.value

            token = self._take_lease(key)
            if not isinstance(token, str):
                return envelope.value

            metrics.refreshed(self.domain)
            return self._build_and_store(builder, key, token, ttl)

        metrics.lookup(self.domain, "miss")
        token = self._take_lease(key)
        if token is _UNAVAILABLE:
            return self._produce(builder)

        if token is None:
            envelope = self._wait_for_other_build(key)
            if envelope is not None:
                return envelope.value

            return self._produce(builder)

        return self._build_and_store(builder, key, token, ttl)

    async def aget_or_build(
        self,
        builder: Builder,
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> T:
        """Async read-through. ``builder`` may be sync or return an awaitable."""

        if not self._usable():
            return await self._aproduce(builder)

        key = await self._aentry_key(ident, scope_id)
        envelope = await self._aread(key)
        if envelope is not None:
            if not self._refresh_early(envelope):
                metrics.lookup(self.domain, "negative" if envelope.missing else "hit")
                return envelope.value

            token = await self._atake_lease(key)
            if not isinstance(token, str):
                return envelope.value

            metrics.refreshed(self.domain)
            return await self._abuild_and_store(builder, key, token, ttl)

        metrics.lookup(self.domain, "miss")
        token = await self._atake_lease(key)
        if token is _UNAVAILABLE:
            return await self._aproduce(builder)

        if token is None:
            envelope = await self._await_other_build(key)
            if envelope is not None:
                return envelope.value

            return await self._aproduce(builder)

        return await self._abuild_and_store(builder, key, token, ttl)

    def _produce(self, builder: Builder) -> Any:
        return self.serializer.coerce(builder())

    async def _aproduce(self, builder: Builder) -> Any:
        return self.serializer.coerce(await _call(builder))

    def _refresh_early(self, envelope: Envelope) -> bool:
        """XFetch: the closer to expiry and the slower the build, the likelier."""

        if envelope.missing or envelope.build_seconds <= 0:
            return False

        nudge = (
            -envelope.build_seconds
            * self.early_refresh_beta
            * math.log(1.0 - random.random())
        )
        return time.time() + nudge >= envelope.expires_at

    def _take_lease(self, key: str) -> Any:
        token = uuid.uuid4().hex
        lease = keys.lease_key(key)
        taken = self._guard(
            lambda: self.backend.add(lease, token, self.lease_seconds),
            default=_UNAVAILABLE,
        )
        if taken is _UNAVAILABLE:
            return _UNAVAILABLE

        return token if taken else None

    async def _atake_lease(self, key: str) -> Any:
        token = uuid.uuid4().hex
        lease = keys.lease_key(key)
        taken = await self._aguard(
            lambda: self.backend.aadd(lease, token, self.lease_seconds),
            default=_UNAVAILABLE,
        )
        if taken is _UNAVAILABLE:
            return _UNAVAILABLE

        return token if taken else None

    def _build_and_store(
        self, builder: Builder, key: str, token: str, ttl: int | None
    ) -> Any:
        started = time.perf_counter()

        try:
            value = self._produce(builder)
        except BaseException:
            self._guard(lambda: self.backend.delete(keys.lease_key(key)))
            raise

        envelope = self._finished(value, started, ttl)
        raw = self.serializer.dumps(envelope)
        lifetime = max(1, round(envelope.expires_at - time.time()))
        self._guard(
            lambda: self.backend.set_if_token(
                key, raw, lifetime, keys.lease_key(key), token
            )
        )

        return value

    async def _abuild_and_store(
        self, builder: Builder, key: str, token: str, ttl: int | None
    ) -> Any:
        started = time.perf_counter()

        try:
            value = await self._aproduce(builder)
        except BaseException:
            await self._aguard(lambda: self.backend.adelete(keys.lease_key(key)))
            raise

        envelope = self._finished(value, started, ttl)
        raw = self.serializer.dumps(envelope)
        lifetime = max(1, round(envelope.expires_at - time.time()))
        await self._aguard(
            lambda: self.backend.aset_if_token(
                key, raw, lifetime, keys.lease_key(key), token
            )
        )

        return value

    def _finished(self, value: Any, started: float, ttl: int | None) -> Envelope:
        seconds = time.perf_counter() - started
        metrics.built(self.domain, seconds)

        if value is None:
            return Envelope(None, time.time() + self.negative_ttl, missing=True)

        return Envelope(value, time.time() + self._ttl(ttl), build_seconds=seconds)

    def _wait_for_other_build(self, key: str) -> Envelope | None:
        deadline = time.monotonic() + self.lease_wait_seconds
        while time.monotonic() < deadline:
            time.sleep(_LEASE_POLL_SECONDS)
            envelope = self._read(key)
            if envelope is not None:
                metrics.lease_waited(self.domain, "served")
                return envelope

        metrics.lease_waited(self.domain, "timed_out")
        return None

    async def _await_other_build(self, key: str) -> Envelope | None:
        deadline = time.monotonic() + self.lease_wait_seconds
        while time.monotonic() < deadline:
            await asyncio.sleep(_LEASE_POLL_SECONDS)
            envelope = await self._aread(key)
            if envelope is not None:
                metrics.lease_waited(self.domain, "served")
                return envelope

        metrics.lease_waited(self.domain, "timed_out")
        return None

    def _read(self, key: str) -> Envelope | None:
        return self._decode(self._guard(lambda: self.backend.get(key)))

    async def _aread(self, key: str) -> Envelope | None:
        return self._decode(await self._aguard(lambda: self.backend.aget(key)))

    def _decode(self, raw: Any) -> Envelope | None:
        if raw is None:
            return None
        try:
            return self.serializer.loads(raw)
        except Exception as error:  # noqa: BLE001 - an unreadable entry is a miss
            metrics.breaker.failed(self.domain, error)
            return None

    # -------------------------------------------------------------- counters

    def incrby(
        self,
        delta: int = 1,
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> int | None:
        key = self.key(ident, scope_id=scope_id)
        return self._guard(lambda: self.backend.incr(key, delta, self._ttl(ttl)))

    async def aincrby(
        self,
        delta: int = 1,
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> int | None:
        key = self.key(ident, scope_id=scope_id)
        return await self._aguard(
            lambda: self.backend.aincr(key, delta, self._ttl(ttl))
        )

    def decrby(self, delta: int = 1, ident: object = None, **kwargs: Any) -> int | None:
        return self.incrby(-delta, ident, **kwargs)

    async def adecrby(
        self, delta: int = 1, ident: object = None, **kwargs: Any
    ) -> int | None:
        return await self.aincrby(-delta, ident, **kwargs)

    def get_counter(
        self, ident: object = None, *, scope_id: object = None
    ) -> int | None:
        key = self.key(ident, scope_id=scope_id)
        raw = self._guard(lambda: self.backend.get(key))
        return None if raw is None else int(raw)

    async def aget_counter_or_build(
        self,
        builder: Builder,
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> int:
        """A plain integer counter, counted from the database when missing.

        Counters are stored bare (no envelope) so ``incrby`` can adjust them.
        """

        key = self.key(ident, scope_id=scope_id)
        raw = await self._aguard(lambda: self.backend.aget(key))
        if raw is not None:
            metrics.lookup(self.domain, "hit")
            return int(raw)

        metrics.lookup(self.domain, "miss")
        count = int(await _call(builder))
        await self._aguard(lambda: self.backend.aadd(key, count, self._ttl(ttl)))

        return count

    def delete_counter(self, ident: object = None, *, scope_id: object = None) -> None:
        key = self.key(ident, scope_id=scope_id)
        run_now_and_after_commit(lambda: self._guard(lambda: self.backend.delete(key)))

    # ------------------------------------------------- hashes, sets, zsets
    # Hash values are JSON (through the repository's schema); set and sorted
    # set members are strings such as ids. Every write refreshes the TTL.

    def _structured(self) -> RedisBackend:
        if not self.backend.supports_structures:
            raise TypeError(
                f"{type(self).__name__}: the {self.backend.name} backend "
                "has no hashes or sets."
            )

        return self.backend

    def hget(self, field: str, ident: object = None, *, scope_id: object = None) -> Any:
        key = self.key(ident, scope_id=scope_id)
        raw = self._guard(lambda: self._structured().sync_redis().hget(key, field))
        return None if raw is None else self.serializer.loads_plain(raw)

    async def ahget(
        self, field: str, ident: object = None, *, scope_id: object = None
    ) -> Any:
        key = self.key(ident, scope_id=scope_id)
        raw = await self._aguard(
            lambda: self._structured().async_redis().hget(key, field)
        )
        return None if raw is None else self.serializer.loads_plain(raw)

    def hgetall(
        self, ident: object = None, *, scope_id: object = None
    ) -> dict[str, Any]:
        key = self.key(ident, scope_id=scope_id)
        raw = self._guard(
            lambda: self._structured().sync_redis().hgetall(key), default={}
        )
        return self._decode_hash(raw)

    async def ahgetall(
        self, ident: object = None, *, scope_id: object = None
    ) -> dict[str, Any]:
        key = self.key(ident, scope_id=scope_id)
        raw = await self._aguard(
            lambda: self._structured().async_redis().hgetall(key), default={}
        )
        return self._decode_hash(raw)

    def _decode_hash(self, raw: dict) -> dict[str, Any]:
        return {
            _text(field): self.serializer.loads_plain(value)
            for field, value in raw.items()
        }

    def hset_many(
        self,
        fields: Mapping[str, Any],
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> None:
        with self.pipeline() as pipe:
            pipe.hset_many(fields, ident, scope_id=scope_id, ttl=ttl)

    async def ahset_many(
        self,
        fields: Mapping[str, Any],
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> None:
        async with self.apipeline() as pipe:
            pipe.hset_many(fields, ident, scope_id=scope_id, ttl=ttl)

    def hincrby(
        self,
        field: str,
        delta: int = 1,
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> None:
        with self.pipeline() as pipe:
            pipe.hincrby(field, delta, ident, scope_id=scope_id, ttl=ttl)

    async def ahincrby(
        self,
        field: str,
        delta: int = 1,
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> None:
        async with self.apipeline() as pipe:
            pipe.hincrby(field, delta, ident, scope_id=scope_id, ttl=ttl)

    def hdel(self, *fields: str, ident: object = None, scope_id: object = None) -> None:
        key = self.key(ident, scope_id=scope_id)
        self._guard(lambda: self._structured().sync_redis().hdel(key, *fields))

    async def ahdel(
        self, *fields: str, ident: object = None, scope_id: object = None
    ) -> None:
        key = self.key(ident, scope_id=scope_id)
        await self._aguard(lambda: self._structured().async_redis().hdel(key, *fields))

    def sadd(
        self,
        *members: object,
        ident: object = None,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> None:
        with self.pipeline() as pipe:
            pipe.sadd(*members, ident=ident, scope_id=scope_id, ttl=ttl)

    async def asadd(
        self,
        *members: object,
        ident: object = None,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> None:
        async with self.apipeline() as pipe:
            pipe.sadd(*members, ident=ident, scope_id=scope_id, ttl=ttl)

    def srem(
        self, *members: object, ident: object = None, scope_id: object = None
    ) -> None:
        key = self.key(ident, scope_id=scope_id)
        self._guard(
            lambda: self._structured().sync_redis().srem(key, *map(str, members))
        )

    async def asrem(
        self, *members: object, ident: object = None, scope_id: object = None
    ) -> None:
        key = self.key(ident, scope_id=scope_id)
        await self._aguard(
            lambda: self._structured().async_redis().srem(key, *map(str, members))
        )

    def smembers(self, ident: object = None, *, scope_id: object = None) -> set[str]:
        key = self.key(ident, scope_id=scope_id)
        raw = self._guard(
            lambda: self._structured().sync_redis().smembers(key), default=set()
        )
        return {_text(member) for member in raw}

    async def asmembers(
        self, ident: object = None, *, scope_id: object = None
    ) -> set[str]:
        key = self.key(ident, scope_id=scope_id)
        raw = await self._aguard(
            lambda: self._structured().async_redis().smembers(key), default=set()
        )
        return {_text(member) for member in raw}

    def sismember(
        self, member: object, ident: object = None, *, scope_id: object = None
    ) -> bool:
        key = self.key(ident, scope_id=scope_id)
        return bool(
            self._guard(
                lambda: self._structured().sync_redis().sismember(key, str(member)),
                default=False,
            )
        )

    async def asismember(
        self, member: object, ident: object = None, *, scope_id: object = None
    ) -> bool:
        key = self.key(ident, scope_id=scope_id)
        return bool(
            await self._aguard(
                lambda: self._structured().async_redis().sismember(key, str(member)),
                default=False,
            )
        )

    def zadd(
        self,
        scores: Mapping[object, float],
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> None:
        with self.pipeline() as pipe:
            pipe.zadd(scores, ident, scope_id=scope_id, ttl=ttl)

    async def azadd(
        self,
        scores: Mapping[object, float],
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ) -> None:
        async with self.apipeline() as pipe:
            pipe.zadd(scores, ident, scope_id=scope_id, ttl=ttl)

    def zrange_by_score(
        self,
        low: float,
        high: float,
        ident: object = None,
        *,
        scope_id: object = None,
        limit: int | None = None,
    ) -> list[str]:
        key = self.key(ident, scope_id=scope_id)
        start = 0 if limit else None  # redis wants both start and num, or neither
        raw = self._guard(
            lambda: (
                self._structured()
                .sync_redis()
                .zrangebyscore(key, low, high, start=start, num=limit)
            ),
            default=[],
        )

        return [_text(member) for member in raw]

    async def azrange_by_score(
        self,
        low: float,
        high: float,
        ident: object = None,
        *,
        scope_id: object = None,
        limit: int | None = None,
    ) -> list[str]:
        key = self.key(ident, scope_id=scope_id)
        start = 0 if limit else None  # redis wants both start and num, or neither
        raw = await self._aguard(
            lambda: (
                self._structured()
                .async_redis()
                .zrangebyscore(key, low, high, start=start, num=limit)
            ),
            default=[],
        )

        return [_text(member) for member in raw]

    def zrem(
        self, *members: object, ident: object = None, scope_id: object = None
    ) -> None:
        key = self.key(ident, scope_id=scope_id)
        self._guard(
            lambda: self._structured().sync_redis().zrem(key, *map(str, members))
        )

    async def azrem(
        self, *members: object, ident: object = None, scope_id: object = None
    ) -> None:
        key = self.key(ident, scope_id=scope_id)
        await self._aguard(
            lambda: self._structured().async_redis().zrem(key, *map(str, members))
        )

    # -------------------------------------------------------------- pipelines

    @contextmanager
    def pipeline(self):
        """Queue several writes and send them in one round trip on exit."""

        redis = self._structured().sync_redis()
        with redis.pipeline(transaction=False) as raw:
            pipe = CachePipeline(self, raw)
            yield pipe

            if pipe.queued:
                self._guard(raw.execute)

    @asynccontextmanager
    async def apipeline(self):
        redis = self._structured().async_redis()
        async with redis.pipeline(transaction=False) as raw:
            pipe = CachePipeline(self, raw)
            yield pipe

            if pipe.queued:
                await self._aguard(raw.execute)


class CachePipeline:
    """Commands queued on a Redis pipeline, with the repository's keys and TTLs.

    Commands only queue (no I/O), so the same class serves sync and async
    pipelines; the context manager sends them.
    """

    def __init__(self, repository: BaseCacheRepository, raw: Any) -> None:
        self.repository = repository
        self.raw = raw
        self.queued = 0

    def _key(self, ident: object, scope_id: object) -> str:
        return self.repository.key(ident, scope_id=scope_id)

    def _expire(self, key: str, ttl: int | None) -> None:
        self.raw.expire(key, self.repository._ttl(ttl))

    def set(
        self,
        value: Any,
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ):
        ttl = self.repository._ttl(ttl)
        raw = self.repository.serializer.dumps(_envelope(value, ttl))
        self.raw.set(self._key(ident, scope_id), raw, ex=ttl)
        self.queued += 1

        return self

    def delete(self, ident: object = None, *, scope_id: object = None):
        key = self._key(ident, scope_id)
        self.raw.unlink(key, keys.lease_key(key))
        self.queued += 1

        return self

    def incrby(
        self,
        delta: int = 1,
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ):
        key = self._key(ident, scope_id)
        self.raw.incrby(key, delta)
        self.raw.expire(key, self.repository._ttl(ttl), nx=True)
        self.queued += 1

        return self

    def hset_many(
        self,
        fields: Mapping[str, Any],
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ):
        key = self._key(ident, scope_id)
        dump = self.repository.serializer.dumps_plain
        self.raw.hset(
            key, mapping={field: dump(value) for field, value in fields.items()}
        )
        self._expire(key, ttl)
        self.queued += 1

        return self

    def hincrby(
        self,
        field: str,
        delta: int = 1,
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ):
        key = self._key(ident, scope_id)
        self.raw.hincrby(key, field, delta)
        self._expire(key, ttl)
        self.queued += 1

        return self

    def sadd(
        self,
        *members: object,
        ident: object = None,
        scope_id: object = None,
        ttl: int | None = None,
    ):
        key = self._key(ident, scope_id)
        self.raw.sadd(key, *map(str, members))
        self._expire(key, ttl)
        self.queued += 1

        return self

    def zadd(
        self,
        scores: Mapping[object, float],
        ident: object = None,
        *,
        scope_id: object = None,
        ttl: int | None = None,
    ):
        key = self._key(ident, scope_id)
        self.raw.zadd(key, {str(member): score for member, score in scores.items()})
        self._expire(key, ttl)
        self.queued += 1

        return self


def _envelope(value: Any, ttl: int) -> Envelope:
    if value is None:
        return Envelope(None, time.time() + ttl, missing=True)
    return Envelope(value, time.time() + ttl)


def _fresh_generation() -> int:
    return time.time_ns() // 1_000_000


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


async def _call(builder: Builder) -> Any:
    result = builder()
    if inspect.isawaitable(result):
        return await result

    return result
