"""The service-v1 quality grader (INS-40a).

One chat-model call grades a finished conversation against five dimensions,
each scored 0-20 with evidence that cites numbered transcript turns. The
answer is validated strictly: anything malformed raises ``GradingFailed`` so
the caller records a failure instead of a placeholder score.

Jev is not used here: its answers are closed-form (score/confidence) and
cannot cite evidence. See the S29-grader ledger ruling.
"""

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

from django.conf import settings

from apps.ai_core.chat import (
    LlmUnavailable,
    after_call_model_name,
    build_chat_model,
    chat_model_configured,
    message_text,
)
from apps.ai_core.prices import cost_usd
from apps.common.db import release_db_connection

logger = logging.getLogger(__name__)

RUBRIC_KEY = "service-v1"
PROMPT_VERSION = "service-v1.5"
DIMENSION_MAX = 20
MAX_TURNS = 200
MAX_TURN_CHARS = 600
# A knowledge search returns about 3,500: cut shorter, a correct answer looks made up.
MAX_TOOL_CHARS = 4000

DIMENSIONS: dict[str, str] = {
    "Accuracy": (
        "Information and actions given were correct and consistent with what "
        "the customer said and what the tools returned. No invented facts."
    ),
    "Empathy & tone": (
        "Courteous, calm and acknowledging the customer's situation; no "
        "dismissive or robotic replies."
    ),
    "Greeting & ID&V": (
        "Opened with a proper greeting and verified identity before account "
        "details or changes, when the request needed it."
    ),
    "Policy compliance": (
        "Followed disclosure, data-protection and escalation policy; did not "
        "share sensitive data or promise what policy forbids."
    ),
    "Understanding need": (
        "Identified the real reason for contact, asked clarifying questions "
        "and confirmed the outcome with the customer."
    ),
}

_SYSTEM_PROMPT = (
    "You are a strict contact-centre quality assessor. Grade the conversation "
    "against the rubric below. Each dimension is scored as an integer from 0 "
    f"to {DIMENSION_MAX}. Base every score only on the numbered turns and the "
    "tool results; never invent events. A line starting (tool) is what a system "
    "returned to the agent at that point: treat it as true, and as something the "
    "customer did not see. An action or fact it supports is not an "
    "invention. For every dimension give 1 or 2 evidence items, each citing the turn "
    "number it comes from and a note of at most 20 words explaining "
    "why it raised or lowered the score. If a dimension does not apply (for "
    "example no identity check was needed), score it on whether the agent "
    "behaved correctly and cite the turn that shows it.\n\n"
    "Rubric:\n{rubric}\n\n"
    "Reply with JSON only, no prose, in exactly this shape:\n"
    '{{"dimensions": {{"<dimension name>": {{"score": <int>, '
    '"evidence": [{{"turn": <int>, "note": "<text>"}}]}}}}}}'
)

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class GradingFailed(RuntimeError):
    """The model answered, but not with a usable grade."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class GradeResult:
    scores: dict[str, int]
    evidence: list[dict[str, Any]]
    total_score: int
    model_name: str
    prompt_version: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    usage: dict[str, Any] = field(default_factory=dict)


def _rubric_text() -> str:
    return "\n".join(
        f"- {label} (0-{DIMENSION_MAX}): {description}"
        for label, description in DIMENSIONS.items()
    )


def _turns_text(
    turns: list[dict[str, Any]], tool_results: list[dict[str, Any]] | None = None
) -> str:
    """Numbered turns, each followed by the tool results that came after it."""

    lines = []
    after: dict[int, list[str]] = {}
    for item in tool_results or []:
        text = str(item["result"])
        if len(text) > MAX_TOOL_CHARS:
            text = f"{text[:MAX_TOOL_CHARS]} [there was more, not shown here]"

        after.setdefault(item["after_turn"], []).append(
            f"(tool) {item['name']}: {text}"
        )

    lines.extend(after.get(-1, []))

    for turn in turns[:MAX_TURNS]:
        text = str(turn.get("text") or "")[:MAX_TURN_CHARS]
        lines.append(f"[{turn['index']}] {turn.get('speaker') or 'unknown'}: {text}")
        lines.extend(after.get(turn["index"], []))

    return "\n".join(lines)


def _usage(response: Any) -> tuple[int, int]:
    usage = getattr(response, "usage_metadata", None) or {}
    if not isinstance(usage, dict):
        return 0, 0

    return int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)


def _parse(raw: str, *, turn_indexes: set[int]) -> tuple[dict, list]:
    """Read the grader's JSON and refuse anything incomplete.

    Every dimension needs a score in range, and every piece of evidence must point
    at a turn that exists. Failing the whole grade is safer than showing a score
    nobody can trace. ``bool`` is refused by name because Python counts it as an
    ``int``.
    """

    text = _FENCE.sub("", raw.strip())

    try:
        body = json.loads(text)
    except ValueError as exc:
        raise GradingFailed("invalid_json") from exc

    dimensions = body.get("dimensions") if isinstance(body, dict) else None
    if not isinstance(dimensions, dict):
        raise GradingFailed("missing_dimensions")

    scores: dict[str, int] = {}
    evidence: list[dict[str, Any]] = []
    for label in DIMENSIONS:
        entry = dimensions.get(label)
        if not isinstance(entry, dict):
            raise GradingFailed(f"missing_dimension:{label}")

        score = entry.get("score")
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            raise GradingFailed(f"invalid_score:{label}")
        if not 0 <= score <= DIMENSION_MAX:
            raise GradingFailed(f"score_out_of_range:{label}")

        scores[label] = round(score)
        for item in entry.get("evidence") or []:
            if not isinstance(item, dict):
                raise GradingFailed(f"invalid_evidence:{label}")

            turn = item.get("turn")
            if isinstance(turn, bool) or not isinstance(turn, int):
                raise GradingFailed(f"invalid_evidence:{label}")
            if turn not in turn_indexes:
                raise GradingFailed(f"evidence_turn_out_of_range:{label}")

            evidence.append(
                {
                    "dimension": label,
                    "turn": turn,
                    "note": str(item.get("note") or "")[:500],
                }
            )

    return scores, evidence


class QualityGrader:
    def __init__(self) -> None:
        self._model = after_call_model_name()

    @property
    def available(self) -> bool:
        return chat_model_configured(model=self._model)

    @property
    def model_name(self) -> str:
        return self._model

    async def grade(
        self,
        *,
        turns: list[dict[str, Any]],
        context: dict[str, Any],
        tool_results: list[dict[str, Any]] | None = None,
    ) -> GradeResult:
        if not self.available:
            raise LlmUnavailable("No AI provider configured.")
        if not turns:
            raise GradingFailed("no_conversation_text")

        from langchain_core.messages import HumanMessage, SystemMessage

        messages = [
            SystemMessage(content=_SYSTEM_PROMPT.format(rubric=_rubric_text())),
            HumanMessage(
                content=json.dumps(context, default=str)
                + "\n\nTranscript turns:\n"
                + _turns_text(turns, tool_results)
            ),
        ]

        started = time.monotonic()

        try:
            # Fits inside the 30s Temporal activity; a timeout records a failed grade.
            llm = build_chat_model(
                model=self._model,
                temperature=0,
                timeout=25,
                max_retries=0,
                effort="medium",
            )

            await release_db_connection()
            response = await llm.ainvoke(messages)
        except LlmUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("Quality grader LLM failed: %s", exc)
            raise LlmUnavailable("AI provider failed.") from exc

        latency_ms = int((time.monotonic() - started) * 1000)

        scores, evidence = _parse(
            message_text(response),
            turn_indexes={int(turn["index"]) for turn in turns[:MAX_TURNS]},
        )
        input_tokens, output_tokens = _usage(response)

        return GradeResult(
            scores=scores,
            evidence=evidence,
            total_score=sum(scores.values()),
            model_name=self._model,
            prompt_version=PROMPT_VERSION,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
        )


def estimate_cost_usd(
    *, input_tokens: int, output_tokens: int, model: str = ""
) -> float | None:
    """At the operator's per-million-token prices when set, else the model's."""

    price_in = float(getattr(settings, "AI_PRICE_INPUT_PER_MTOK_USD", 0) or 0)
    price_out = float(getattr(settings, "AI_PRICE_OUTPUT_PER_MTOK_USD", 0) or 0)
    if not price_in and not price_out:
        known = cost_usd(model, input_tokens=input_tokens, output_tokens=output_tokens)
        return None if known is None else float(known)

    return round((input_tokens * price_in + output_tokens * price_out) / 1e6, 6)
