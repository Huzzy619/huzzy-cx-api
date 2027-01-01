"""Watching a live conversation over the workspace socket (ASK-UI-30).

A live card sends ``watch`` when it shows and every 20 seconds while it
does, and ``unwatch`` when it goes away. The first ``watch`` checks access
and answers ``watch.ok`` with what was said so far and the latest summary,
so the card catches up; later ones only keep the viewer counted.
"""

import asyncio
from uuid import UUID

from apps.assistant.live import lines, summary, watchers
from apps.assistant.live.access import can_follow
from apps.common.security import SecurityContext

CATCH_UP_LINES = 6


def interaction_id_of(payload: dict) -> str | None:
    try:
        return str(UUID(str(payload.get("interaction_id"))))
    except ValueError:
        return None


async def start(
    principal: SecurityContext, interaction_id: str, viewer: str
) -> dict | None:
    """Check access and count the viewer; None when they may not follow it."""

    if not await can_follow(principal, interaction_id):
        return None

    await asyncio.to_thread(watchers.watch, interaction_id, viewer)

    return {
        "interaction_id": interaction_id,
        "lines": await asyncio.to_thread(lines.recent, interaction_id, CATCH_UP_LINES),
        "summary": await asyncio.to_thread(summary.current, interaction_id),
    }


async def keep(interaction_id: str, viewer: str) -> None:
    await asyncio.to_thread(watchers.watch, interaction_id, viewer)


async def stop(interaction_id: str, viewer: str) -> None:
    await asyncio.to_thread(watchers.unwatch, interaction_id, viewer)
