"""Why a live conversation may need attention (ASK-CI-43).

Plain rules over what is known now, each with a reason a supervisor can read
and a weight for ranking: a customer asking for a person, negative or
worsening sentiment (AI-judged, from the rolling summary), repeated tool
failures, a long wait for a person, and a call running far longer than usual.
"""

import re
from dataclasses import dataclass
from typing import Any

ASKS_FOR_PERSON = re.compile(
    r"\b(speak|talk|put me through) to (a |an |the |your )?"
    r"(human|person|real person|agent|someone|manager|supervisor)\b"
    r"|\breal person\b|\bhuman agent\b",
    re.IGNORECASE,
)
WAIT_SECONDS = 120  # waiting for a person longer than this, when the queue sets none
LONG_FACTOR = 2  # a call this many times longer than the typical one
LONG_AT_LEAST = 5 * 60
FAILED_TOOLS = 2


@dataclass(frozen=True)
class Signal:
    key: str
    reason: str
    weight: int


def minutes(seconds: float) -> str:
    return f"{max(1, round(seconds / 60))}m"


def signals(
    *,
    handled_by: str,
    elapsed_seconds: float | None,
    lines: list[dict[str, Any]],
    summary: dict[str, Any] | None,
    failed_tools: int,
    typical_seconds: float | None,
    wait_limit_seconds: float | None,
) -> list[Signal]:
    """Reasons a live conversation may need a person, each with a weight.

    Asking for a person weighs the most, together with sounding negative and
    getting worse. A long call is judged against the usual length for similar
    calls, with a floor so short calls are never flagged.
    """

    found = []

    if any(
        line.get("speaker") == "Customer"
        and ASKS_FOR_PERSON.search(line.get("text", ""))
        for line in lines
    ):
        found.append(Signal("asks_for_person", "Customer asked for a person", 3))

    if summary:
        negative = summary.get("sentiment") == "negative"
        worsening = summary.get("trend") == "worsening"
        if negative or worsening:
            reason = (
                "Customer sounds negative and it's getting worse"
                if negative and worsening
                else "Customer sounds negative"
                if negative
                else "Customer's mood is getting worse"
            )
            found.append(
                Signal("sentiment", f"{reason} (AI-judged)", 1 + negative + worsening)
            )

    if failed_tools >= FAILED_TOOLS:
        found.append(Signal("tool_failures", f"{failed_tools} tool calls failed", 2))

    limit = wait_limit_seconds or WAIT_SECONDS
    if handled_by == "waiting" and elapsed_seconds and elapsed_seconds >= limit:
        found.append(
            Signal("long_wait", f"Waiting {minutes(elapsed_seconds)} for a person", 2)
        )

    if (
        typical_seconds
        and elapsed_seconds
        and elapsed_seconds >= max(LONG_FACTOR * typical_seconds, LONG_AT_LEAST)
    ):
        reason = f"On for {minutes(elapsed_seconds)}"
        found.append(
            Signal("long_call", f"{reason}; usually {minutes(typical_seconds)}", 1)
        )

    return found
