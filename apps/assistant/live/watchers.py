"""Who is watching a live conversation (ASK-CI-42).

A client watching a live card sends ``watch`` every 20 seconds; each watch
keeps that viewer for 45 seconds. The rolling summary runs only for
conversations with a viewer, once per conversation however many watch.
"""

import time

from apps.common import redis_sync

VIEWER_TTL_SECONDS = 45
WATCHED = "live:watched"


def _key(interaction_id) -> str:
    return f"live:viewers:{interaction_id}"


def watch(interaction_id, viewer: str) -> None:
    redis = redis_sync.client()
    pipe = redis.pipeline()
    pipe.zadd(_key(interaction_id), {viewer: time.time() + VIEWER_TTL_SECONDS})
    pipe.expire(_key(interaction_id), VIEWER_TTL_SECONDS)
    pipe.sadd(WATCHED, str(interaction_id))
    pipe.execute()


def unwatch(interaction_id, viewer: str) -> None:
    redis_sync.client().zrem(_key(interaction_id), viewer)


def viewers(interaction_id) -> int:
    redis = redis_sync.client()
    redis.zremrangebyscore(_key(interaction_id), 0, time.time())
    return int(redis.zcard(_key(interaction_id)))


def watched() -> list[str]:
    """Conversations someone is watching now; forgets the rest."""

    redis = redis_sync.client()
    live = []
    for interaction_id in redis.smembers(WATCHED):
        if viewers(interaction_id):
            live.append(interaction_id)
        else:
            redis.srem(WATCHED, interaction_id)

    return live
