"""BaseCacheRepository against a real Redis (the testcontainer)."""

import asyncio
import uuid

import pytest
from django.db import transaction
from django.test import override_settings
from pydantic import BaseModel

from apps.common.cache_layer import BaseCacheRepository, Scope, keys
from apps.common.cache_layer import client as cache_client
from apps.common.cache_layer.backends import DjangoCacheBackend, redis_backend
from apps.common.cache_layer.metrics import breaker

pytestmark = pytest.mark.integration


class Item(BaseModel):
    id: str
    name: str


class ItemCache(BaseCacheRepository[Item]):
    domain = "items"
    scope = Scope.ORG
    schema = Item
    ttl = 60


class ItemListCache(BaseCacheRepository[list[Item]]):
    domain = "item-list"
    scope = Scope.ORG
    schema = list[Item]
    ttl = 60
    generation = "items"


class CounterCache(BaseCacheRepository[int]):
    domain = "counter"
    scope = Scope.USER


class TagsCache(BaseCacheRepository[dict]):
    domain = "tags"


class AuthLikeCache(BaseCacheRepository[dict]):
    domain = "auth-like"
    scope = Scope.AUTH
    backend = DjangoCacheBackend()


items = ItemCache()
item_lists = ItemListCache()
counters = CounterCache()
tags = TagsCache()
auth_like = AuthLikeCache()


def org() -> str:
    return str(uuid.uuid4())


def raw_ttl(key: str) -> int:
    return cache_client.sync_client().ttl(key)


class Counted:
    def __init__(self, value):
        self.value = value
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.value


# --- keys ------------------------------------------------------------------


def test_keys_carry_scope_owner_and_hash_params():
    owner = org()
    key = items.key({"b": 2, "a": 1}, scope_id=owner)
    assert key.startswith(f"cache-test:v1:org:{owner}:items:")
    assert key == items.key({"a": 1, "b": 2}, scope_id=owner)

    with pytest.raises(ValueError):
        items.key("x")  # an org key without its organisation


def test_auth_keys_have_no_owner_segment():
    assert auth_like.key("abc") == "cache-test:v1:auth:auth-like:abc"


# --- read-through ------------------------------------------------------------


def test_get_or_build_builds_once_then_hits():
    owner = org()
    builder = Counted(Item(id="1", name="one"))
    first = items.get_or_build(builder, "1", scope_id=owner)
    second = items.get_or_build(builder, "1", scope_id=owner)
    assert first == second == Item(id="1", name="one")
    assert isinstance(second, Item)
    assert builder.calls == 1


async def test_async_get_or_build_accepts_async_builders():
    owner = org()
    calls = 0

    async def build():
        nonlocal calls
        calls += 1
        return Item(id="2", name="two")

    assert await items.aget_or_build(build, "2", scope_id=owner) == Item(
        id="2", name="two"
    )
    assert await items.aget_or_build(build, "2", scope_id=owner) == Item(
        id="2", name="two"
    )
    assert calls == 1


def test_not_found_is_cached_briefly():
    owner = org()
    builder = Counted(None)
    assert items.get_or_build(builder, "missing", scope_id=owner) is None
    assert items.get_or_build(builder, "missing", scope_id=owner) is None
    assert builder.calls == 1
    assert 0 < raw_ttl(items.key("missing", scope_id=owner)) <= items.negative_ttl


def test_every_write_has_a_ttl():
    owner = org()
    items.set(Item(id="1", name="x"), "1", scope_id=owner)
    items.set_many({"2": Item(id="2", name="y")}, scope_id=owner)
    items.get_or_build(lambda: Item(id="3", name="z"), "3", scope_id=owner)
    counters.incrby(3, "c", scope_id=owner)
    tags.hset_many({"a": 1}, "h")
    tags.sadd("x", ident="s")
    tags.zadd({"m": 1.0}, "z")

    with pytest.raises(ValueError):
        redis_backend.set("cache-test:never", b"x", 0)

    for key in cache_client.sync_client().scan_iter(match="cache-test:*"):
        assert raw_ttl(key) > 0, key


def test_invalidation_during_a_build_discards_the_stale_write():
    owner = org()

    def build():
        # Someone changes the row while we are reading it.
        items.delete("1", scope_id=owner)
        return Item(id="1", name="old")

    assert items.get_or_build(build, "1", scope_id=owner).name == "old"
    assert items.get("1", scope_id=owner) is None  # not written back


async def test_concurrent_misses_build_once():
    owner = org()
    calls = 0

    async def build():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)

        return Item(id="1", name="one")

    results = await asyncio.gather(
        *[items.aget_or_build(build, "1", scope_id=owner) for _ in range(50)]
    )
    assert all(result == Item(id="1", name="one") for result in results)
    assert calls == 1


def test_early_refresh_rebuilds_before_expiry(monkeypatch):
    owner = org()
    items.get_or_build(lambda: Item(id="1", name="v1"), "1", scope_id=owner)
    monkeypatch.setattr(ItemCache, "_refresh_early", lambda self, envelope: True)
    assert (
        items.get_or_build(lambda: Item(id="1", name="v2"), "1", scope_id=owner).name
        == "v2"
    )
    monkeypatch.undo()
    assert items.get("1", scope_id=owner).name == "v2"


def test_builder_errors_release_the_lease():
    owner = org()

    def explode():
        raise RuntimeError("db down")

    with pytest.raises(RuntimeError):
        items.get_or_build(explode, "1", scope_id=owner)

    assert (
        cache_client.sync_client().get(keys.lease_key(items.key("1", scope_id=owner)))
        is None
    )


# --- failure handling ----------------------------------------------------------


def test_redis_down_fails_open_and_opens_the_breaker():
    with override_settings(REDIS_URL="redis://127.0.0.1:1"):
        cache_client.reset_pools()
        try:
            builder = Counted(Item(id="1", name="db"))
            for _ in range(6):
                assert items.get_or_build(builder, "1", scope_id=org()).name == "db"

            assert builder.calls == 6
            assert not breaker.allows()
        finally:
            cache_client.reset_pools()


@override_settings(CACHE_LAYER_ENABLED=False)
def test_kill_switch_bypasses_the_cache():
    owner = org()
    builder = Counted(Item(id="1", name="db"))
    items.get_or_build(builder, "1", scope_id=owner)
    items.get_or_build(builder, "1", scope_id=owner)
    assert builder.calls == 2


def test_unreadable_entries_are_misses():
    owner = org()
    cache_client.sync_client().set(items.key("1", scope_id=owner), b"not json", ex=60)
    assert (
        items.get_or_build(lambda: Item(id="1", name="fresh"), "1", scope_id=owner).name
        == "fresh"
    )


# --- invalidation ----------------------------------------------------------------


def test_generation_bump_retires_every_variant():
    owner = org()
    item_lists.set([Item(id="1", name="a")], {"page": 1}, scope_id=owner)
    item_lists.set([Item(id="2", name="b")], {"page": 2}, scope_id=owner)
    item_lists.invalidate(scope_id=owner)
    assert item_lists.get({"page": 1}, scope_id=owner) is None
    assert item_lists.get({"page": 2}, scope_id=owner) is None


def test_generations_are_per_owner():
    mine, theirs = org(), org()
    item_lists.set([], {"page": 1}, scope_id=theirs)
    item_lists.invalidate(scope_id=mine)
    assert item_lists.get({"page": 1}, scope_id=theirs) == []


def test_lost_generation_restarts_from_the_clock():
    owner = org()
    before = item_lists.current_generation(owner)
    cache_client.sync_client().delete(item_lists._generation_key(owner))
    assert item_lists.current_generation(owner) >= before


@pytest.mark.django_db(transaction=True)
def test_invalidate_inside_a_transaction_runs_now_and_after_commit():
    owner = org()

    with transaction.atomic():
        items.set(Item(id="1", name="old"), "1", scope_id=owner)
        items.invalidate("1", scope_id=owner)
        assert items.get("1", scope_id=owner) is None
        # Another request rebuilds from the pre-commit row…
        items.set(Item(id="1", name="old"), "1", scope_id=owner)

    # …and the post-commit pass drops it.
    assert items.get("1", scope_id=owner) is None


# --- counters and structures ---------------------------------------------------


async def test_counters_build_from_source_then_count():
    owner = org()
    assert (
        await counters.aget_counter_or_build(lambda: 4, "unread", scope_id=owner) == 4
    )
    await counters.aincrby(2, "unread", scope_id=owner)
    await counters.adecrby(1, "unread", scope_id=owner)
    assert (
        await counters.aget_counter_or_build(lambda: 0, "unread", scope_id=owner) == 5
    )


def test_hashes_sets_and_sorted_sets():
    tags.hset_many({"a": {"x": 1}, "b": [1, 2]}, "h")
    tags.hincrby("hits", 2, "h2")
    assert tags.hgetall("h") == {"a": {"x": 1}, "b": [1, 2]}
    assert tags.hget("a", "h") == {"x": 1}
    tags.hdel("a", ident="h")
    assert tags.hget("a", "h") is None
    assert tags.hgetall("h2") == {"hits": 2}

    tags.sadd("x", "y", ident="s")
    tags.srem("y", ident="s")
    assert tags.smembers("s") == {"x"}
    assert tags.sismember("x", "s")

    tags.zadd({"late": 20, "early": 10, "never": 99}, "z")
    assert tags.zrange_by_score(0, 50, "z") == ["early", "late"]
    tags.zrem("early", ident="z")
    assert tags.zrange_by_score(0, 50, "z") == ["late"]


async def test_async_pipeline_sends_queued_commands():
    async with tags.apipeline() as pipe:
        pipe.set({"k": 1}, "p1").incrby(5, "p2").sadd("m", ident="p3")

    assert await tags.aget("p1") == {"k": 1}
    assert await tags.asmembers("p3") == {"m"}


def test_django_backend_holds_auth_like_values():
    builder = Counted({"role": "admin"})
    assert auth_like.get_or_build(builder, "m1") == {"role": "admin"}
    assert auth_like.get_or_build(builder, "m1") == {"role": "admin"}
    assert builder.calls == 1
    auth_like.invalidate("m1")
    assert auth_like.get("m1") is None

    with pytest.raises(TypeError):
        auth_like.sadd("x", ident="s")


def test_django_backend_discards_a_build_raced_by_an_invalidation():
    def build():
        auth_like.invalidate("m2")  # a role change lands mid-build
        return {"role": "agent"}

    assert auth_like.get_or_build(build, "m2") == {"role": "agent"}
    assert auth_like.get("m2") is None
