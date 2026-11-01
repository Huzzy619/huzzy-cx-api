"""Activities for the T0 health ping.

The activity has no side effects, so a retry after the worker is killed is safe.
"""

from __future__ import annotations

import asyncio

from temporalio import activity


@activity.defn
async def ping(token: str, delay_seconds: int) -> str:
    remaining = delay_seconds
    while remaining > 0:
        await asyncio.sleep(1)
        remaining -= 1
        activity.heartbeat(remaining)
    return f"pong:{token}"
