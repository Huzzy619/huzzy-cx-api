"""Apply a triage result without blocking the reply already underway."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable

BRIDGE_LINE = "I'll connect you with a colleague now."


def should_interrupt_for_handoff(
    *,
    route: str,
    confidence: float,
    threshold: float = 0.7,
) -> bool:
    return route == "handoff" and float(confidence) >= threshold


async def apply_handoff_decision(
    *,
    route: str,
    confidence: float,
    interrupt: Callable[[], object],
    speak: Callable[[str], Awaitable[object]],
    handoff: Callable[[], Awaitable[object]],
    threshold: float = 0.7,
) -> bool:
    """Interrupt and hand off only for a confident handoff. Otherwise do nothing."""

    if not should_interrupt_for_handoff(
        route=route, confidence=confidence, threshold=threshold
    ):
        return False
    try:
        result = interrupt()
        if inspect.isawaitable(result):
            await result
    except Exception:
        pass
    outcome = await handoff()
    if isinstance(outcome, dict) and outcome.get("status") != "AGENT_RESERVED":
        return False
    await speak(BRIDGE_LINE)
    return True
