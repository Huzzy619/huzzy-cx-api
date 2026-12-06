"""Unlock protected tools after a verified speech or DTMF result."""

import inspect
from typing import Any


async def unlock_verified_tools(agent: Any, tools: list[Any]) -> bool:
    """Replace the agent's tool list. Returns whether the agent accepted it."""

    update = getattr(agent, "update_tools", None)
    if not callable(update):
        return False
    result = update(tools)
    if inspect.isawaitable(result):
        await result
    return True
