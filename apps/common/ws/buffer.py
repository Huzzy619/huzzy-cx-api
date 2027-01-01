"""Short replay buffer for workspace frames (MOB-BE-21).

Every frame published to a workspace group is stamped with an ``id`` and a
millisecond ``ts`` and kept for a few minutes in a Redis sorted set per group.
A client that reconnects sends ``resume`` with ``{"since": ts, "last_id": id}``
and gets the frames it missed, or ``resume.gap`` when the buffer can no longer
prove it has all of them (then the client refetches everything).

Several frames can share a millisecond, so ``since`` is inclusive and
``last_id`` (the last frame the client saw) drops what it already has. Members
carry a per-group sequence prefix so same-millisecond frames replay in publish
order.

Gap detection: whenever entries are trimmed (by age or count) the highest
trimmed score is kept as a watermark. ``since`` below the watermark, or older
than the window, is a gap.

Buffering is best effort. A Redis failure is logged and never blocks a publish.
The client is synchronous with a shared pool because publishers run both in
async code and in sync signal handlers under ``async_to_sync`` (short-lived
event loops that an asyncio pool would not survive).
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any, cast

from django.conf import settings

from apps.common import redis_sync

logger = logging.getLogger(__name__)

WINDOW_MS = 5 * 60 * 1000
MAX_FRAMES = 500

_APPEND = """
local key, mark, seqkey = KEYS[1], KEYS[2], KEYS[3]
local ts, member, cutoff = ARGV[1], ARGV[2], ARGV[3]
local maxn, ttl = tonumber(ARGV[4]), ARGV[5]
local seq = redis.call('INCR', seqkey)
redis.call('ZADD', key, ts, string.format('%016d', seq) .. member)
local hi = nil
local old = redis.call('ZRANGEBYSCORE', key, '-inf', '(' .. cutoff, 'WITHSCORES')
if #old > 0 then
  hi = old[#old]
  redis.call('ZREMRANGEBYSCORE', key, '-inf', '(' .. cutoff)
end
local n = redis.call('ZCARD', key)
if n > maxn then
  local cut = redis.call('ZRANGE', key, 0, n - maxn - 1, 'WITHSCORES')
  hi = cut[#cut]
  redis.call('ZREMRANGEBYRANK', key, 0, n - maxn - 1)
end
if hi then
  local cur = tonumber(redis.call('GET', mark) or '0')
  if tonumber(hi) > cur then redis.call('SET', mark, hi) end
end
redis.call('PEXPIRE', key, ttl)
redis.call('PEXPIRE', mark, ttl)
redis.call('PEXPIRE', seqkey, ttl)
return 1
"""


def _client():
    return redis_sync.client()


def _key(group: str) -> str:
    return f"wsbuf:{group}"


def _mark(group: str) -> str:
    return f"wsbuf:{group}:trimmed"


def _seq(group: str) -> str:
    return f"wsbuf:{group}:seq"


SEQ_WIDTH = 16


def now_ms() -> int:
    return int(time.time() * 1000)


def stamp(frame: str, payload: dict[str, Any], ts: int | None = None) -> dict[str, Any]:
    """The wire frame: ``{type, payload, id, ts}``."""

    return {
        "type": frame,
        "payload": payload,
        "id": uuid.uuid4().hex,
        "ts": ts if ts is not None else now_ms(),
    }


def append(group: str, wire: dict[str, Any]) -> None:
    if not getattr(settings, "WORKSPACE_RESUME_BUFFER", True):
        return
    try:
        _client().eval(
            _APPEND,
            3,
            _key(group),
            _mark(group),
            _seq(group),
            wire["ts"],
            json.dumps(wire, separators=(",", ":"), default=str),
            wire["ts"] - WINDOW_MS,
            MAX_FRAMES,
            WINDOW_MS,
        )
    except Exception:  # noqa: BLE001 - the buffer is best effort
        logger.warning("Could not buffer workspace frame for %s", group, exc_info=True)


def replay(
    groups: list[str],
    since: int,
    now: int | None = None,
    last_id: str | None = None,
) -> list[dict] | None:
    """Frames at or after ``since`` across ``groups``, oldest first, minus
    ``last_id`` and anything published before it in that millisecond; None = gap."""

    now = now if now is not None else now_ms()
    if since < now - WINDOW_MS:
        return None

    try:
        client = _client()
        frames: list[dict] = []
        for group in groups:
            mark = client.get(_mark(group))
            if mark is not None and float(mark) > since:
                return None

            # decode_responses=True: members come back as str.
            members = cast(list[str], client.zrangebyscore(_key(group), since, "+inf"))
            frames.extend(json.loads(raw[SEQ_WIDTH:]) for raw in members)
    except Exception:  # noqa: BLE001 - unknown state is a gap
        logger.warning("Could not read the workspace frame buffer", exc_info=True)
        return None

    seen: set[str] = set()
    unique = []
    # Stable sort: within a group the sequence order survives ties on ts.
    for frame in sorted(frames, key=lambda f: f["ts"]):
        if frame["id"] not in seen:
            seen.add(frame["id"])
            unique.append(frame)

    return _after(unique, last_id)


def _after(frames: list[dict], last_id: str | None) -> list[dict]:
    """Drop what the client already has. Without a known ``last_id`` the frames
    at ``since`` are resent; the client dedupes by id (at-least-once)."""

    if not last_id:
        return frames

    index = next((i for i, f in enumerate(frames) if f["id"] == last_id), None)
    if index is None:
        return frames

    # Everything up to last_id was delivered live, in this order.
    return frames[index + 1 :]
