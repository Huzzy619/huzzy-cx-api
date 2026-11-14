"""Fail-open Jev choice for the live voice call.

A miss leaves the generative reply running. The TypeSafe key stays on the API.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from django.conf import settings

logger = logging.getLogger(__name__)

_ROUTE = "route"
_HANDOFF = "handoff"
_CONTINUE = "continue"


@dataclass(frozen=True)
class ChoiceDecision:
    route: str
    confidence: float
    source: str
    trace: dict


def build_decision_state(*, transcript: str, history: str = "") -> dict[str, str]:
    """Keep the final transcript and a short truncated history."""

    return {
        "transcript": (transcript or "").strip()[:2000],
        "history": (history or "").strip()[:2000],
    }


def get_jev_client():
    """A fresh client per call; its HTTP pool is bound to the running loop."""

    from typesafe_sdk import AsyncTypeSafeClient

    return AsyncTypeSafeClient(
        api_key=settings.TYPESAFE_API_KEY,
        model=getattr(settings, "JEV_MODEL", "jev-latest"),
    )


async def decide_choice(*, transcript: str, history: str = "") -> ChoiceDecision:
    """Ask one continue-or-handoff question. Never raise into the call."""

    if not settings.JEV_ENABLED or not settings.TYPESAFE_API_KEY:
        return _decision(route=_CONTINUE, confidence=0.0, source="disabled")
    try:
        from typesafe_sdk import Choice

        async with get_jev_client() as client:
            response = await client.system_one(
                state=build_decision_state(transcript=transcript, history=history),
                model=getattr(settings, "JEV_MODEL", "jev-latest"),
                questions={
                    _ROUTE: Choice(
                        instructions=(
                            "Should this caller be handed to a human now, "
                            "or should the assistant keep helping?"
                        ),
                        criteria={
                            _HANDOFF: (
                                "The caller asks for a person, an agent, a "
                                "manager, or describes an emergency that a "
                                "human must take."
                            ),
                            _CONTINUE: (
                                "The caller is asking a normal question the "
                                "assistant can keep handling, or the intent "
                                "is unclear."
                            ),
                        },
                    )
                },
            )
        answer = response.answers[_ROUTE]
        confidence = float(answer.confidence)
        choice = str(answer.choice)
    except Exception:
        logger.exception("Jev decide_choice failed")
        return _decision(route=_CONTINUE, confidence=0.0, source="jev_miss")

    threshold = float(settings.JEV_CONFIDENCE_THRESHOLD)
    if choice == _HANDOFF and confidence >= threshold:
        return _decision(route=_HANDOFF, confidence=confidence, source="jev")
    source = "jev_low_confidence" if choice == _HANDOFF else "jev"
    return _decision(route=_CONTINUE, confidence=confidence, source=source)


def _decision(*, route: str, confidence: float, source: str) -> ChoiceDecision:
    return ChoiceDecision(
        route=route,
        confidence=confidence,
        source=source,
        trace={
            "node": _ROUTE,
            "source": source,
            "confidence": confidence,
            "route": route,
        },
    )
