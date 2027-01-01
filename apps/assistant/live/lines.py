"""The live transcript of a conversation in progress (ASK-CI-40, -41).

Each line the customer or the agent says is kept for 15 minutes in a Redis
list per conversation, and sent as a ``transcript.delta`` frame to whoever is
watching it. Voice lines come from the voice worker; chat lines from new
messages. Lines are masked like tool results before they're kept or sent.

Best effort, like every live update: a Redis failure is logged and never
breaks the call.
"""

import asyncio
import json
import logging
import time
from typing import Any

from apps.assistant.tools.redaction import redact_result
from apps.common import redis_sync
from apps.common.ws.publish import publish

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 15 * 60
MAX_LINES = 400
SPEAKERS = {"user": "Customer", "customer": "Customer", "inbound": "Customer"}


def live_group(interaction_id) -> str:
    """Watchers of one conversation (they join with a ``watch`` frame)."""

    return f"interaction.{interaction_id}.live"


def _key(interaction_id) -> str:
    return f"live:lines:{interaction_id}"


def _counter(interaction_id) -> str:
    # Lines ever said: the list is capped, so its length stops growing.
    return f"live:said:{interaction_id}"


def speaker(role: str) -> str:
    return SPEAKERS.get(role, "Agent")


def append(interaction_id, line: dict[str, Any]) -> None:
    key = _key(interaction_id)
    try:
        pipe = redis_sync.client().pipeline()
        pipe.rpush(key, json.dumps(line))
        pipe.ltrim(key, -MAX_LINES, -1)
        pipe.expire(key, WINDOW_SECONDS)
        pipe.incr(_counter(interaction_id))
        pipe.expire(_counter(interaction_id), WINDOW_SECONDS)
        pipe.execute()
    except Exception:  # noqa: BLE001 - live updates are best effort
        logger.warning(
            "live line not kept interaction=%s", interaction_id, exc_info=True
        )


def recent(interaction_id, limit: int = 20) -> list[dict[str, Any]]:
    """The last ``limit`` lines said in the past 15 minutes, oldest first."""

    try:
        raw = redis_sync.client().lrange(_key(interaction_id), -limit, -1)
    except Exception:  # noqa: BLE001
        logger.warning(
            "live lines unreadable interaction=%s", interaction_id, exc_info=True
        )
        return []

    oldest = time.time() - WINDOW_SECONDS
    lines = [json.loads(item) for item in raw]

    return [line for line in lines if line.get("ts", 0) >= oldest]


def said(interaction_id) -> int:
    """How many lines have been said so far (in the last 15 minutes' memory)."""

    try:
        return int(redis_sync.client().get(_counter(interaction_id)) or 0)
    except Exception:  # noqa: BLE001
        return 0


def keep_and_send(*, interaction_id, role: str, text: str, at: float | None):
    """Keep one line and send it to the conversation's watchers. Sync, for
    signal handlers; ``record_line`` is the async form."""

    text = " ".join(str(text or "").split())
    if not text:
        return None

    line = {
        "speaker": speaker(role),
        "text": redact_result(text).value,
        "at": round(at, 1) if at is not None else None,
        "ts": time.time(),
    }

    append(interaction_id, line)

    publish(
        live_group(interaction_id),
        "transcript.delta",
        {"interaction_id": str(interaction_id), "line": line},
    )

    return line


async def record_line(*, interaction_id, role: str, text: str, at: float | None):
    return await asyncio.to_thread(
        keep_and_send, interaction_id=interaction_id, role=role, text=text, at=at
    )
