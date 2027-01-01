"""Apply a triage result without blocking the reply already underway."""

import inspect
from collections.abc import Awaitable, Callable

BRIDGE_LINE = "I'll connect you with a colleague now."


def bridge_line(config) -> str:
    """The agent's own handoff message, when it has one."""

    escalation = config.escalation_config
    configured = (escalation.handoff_message or "").strip() if escalation else ""
    return configured or BRIDGE_LINE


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
    line: str = BRIDGE_LINE,
) -> bool:
    """Hand off on a confident decision, and interrupt only once a person is
    reserved: with nobody free the agent keeps the call and its sentence."""

    if not should_interrupt_for_handoff(
        route=route, confidence=confidence, threshold=threshold
    ):
        return False

    outcome = await handoff()
    if isinstance(outcome, dict) and outcome.get("status") != "AGENT_RESERVED":
        return False

    try:
        result = interrupt()
        if inspect.isawaitable(result):
            await result
    except Exception:
        pass

    await speak(line)
    return True
