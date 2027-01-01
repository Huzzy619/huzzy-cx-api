"""Post-call quality grading (S29, INS-40a). On for every workspace.

Both enrichment paths call ``grade_interaction``: the Celery summary task
(``TEMPORAL_POSTCALL`` off/celery/dual) and the Temporal ``grade_qa`` stage.
It is idempotent: a final ``service-v1`` evaluation is returned as stored and
the model is not called again. A failure records ``status=failed`` with a
reason and no score, and is retried.
"""

import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from django.utils import timezone

from apps.ai_core.chat import LlmUnavailable
from apps.ai_core.quality_grader import (
    RUBRIC_KEY,
    GradeResult,
    GradingFailed,
    QualityGrader,
    estimate_cost_usd,
)
from apps.ai_core.usage import ai_job
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError
from apps.integrations.services.telemetry import capture_event, record_langsmith_run
from apps.interactions.models import (
    CallTranscript,
    Interaction,
    InteractionEvent,
    QualityEvaluation,
)
from apps.interactions.origin import is_direct_call

logger = logging.getLogger(__name__)

# Failures a later attempt cannot fix (a reviewer can still retry by hand
# once, say, a transcript or a model key exists).
_NOT_AUTO_RETRIED = {"no_conversation_text", "llm_unconfigured"}


def _ms(value: datetime | None, origin: datetime | None) -> int | None:
    if value is None or origin is None:
        return None
    return max(int((value - origin).total_seconds() * 1000), 0)


def _when(raw: Any) -> datetime | None:
    """A time from a transcript, which may be in seconds, milliseconds or ISO text."""

    if isinstance(raw, bool):
        return None

    if isinstance(raw, (int, float)) and raw > 0:
        # LiveKit chat items carry epoch seconds; tolerate milliseconds.
        seconds = raw / 1000 if raw > 1e11 else raw
        return datetime.fromtimestamp(seconds, tz=UTC)

    if isinstance(raw, str) and raw:
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if timezone.is_aware(parsed) else timezone.make_aware(parsed)

    return None


def _text(item: dict) -> str:
    """The words of a transcript item, whether stored as text or as parts."""

    content = item.get("content") or item.get("text") or item.get("message")
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                parts.append(str(part.get("text") or part.get("content") or ""))

        content = " ".join(part for part in parts if part)

    return str(content or "").strip()


def build_turns(
    *,
    payload: dict,
    events: list[dict],
    origin: datetime | None,
    ended: datetime | None,
) -> list[dict[str, Any]]:
    """Numbered turns with start/end offsets (ms) on the timeline's axis."""

    from apps.interactions.services.postcall.enrichment import redact_value

    raw: list[tuple[str, str, datetime | None]] = []
    for item in payload.get("history") or []:
        if not isinstance(item, dict):
            continue

        text = _text(item)
        if not text:
            continue

        speaker = str(item.get("role") or item.get("speaker") or "unknown")
        raw.append((speaker, text, _when(item.get("created_at"))))

    if not raw:
        for line in payload.get("lines") or str(payload.get("text") or "").split("\n"):
            speaker, sep, text = str(line).partition(":")
            if str(line).strip():
                raw.append(
                    (speaker.strip(), text.strip(), None)
                    if sep
                    else ("unknown", str(line).strip(), None)
                )

    if not raw:
        for event in events:
            data = event.get("payload") or {}
            text = str(
                data.get("text") or data.get("message") or data.get("body") or ""
            )
            if text.strip():
                speaker = str(data.get("role") or data.get("sender") or "unknown")
                raw.append((speaker, text.strip(), event.get("occurred_at")))

    ended_ms = _ms(ended, origin)
    turns: list[dict[str, Any]] = []
    for index, (speaker, text, at) in enumerate(raw):
        turns.append(
            {
                "index": index,
                "speaker": speaker,
                "text": redact_value(text),
                "start_ms": _ms(at, origin),
                "end_ms": None,
            }
        )

    for index, turn in enumerate(turns):
        if turn["start_ms"] is None:
            continue

        following = next(
            (
                later["start_ms"]
                for later in turns[index + 1 :]
                if later["start_ms"] is not None
            ),
            ended_ms,
        )

        end = following if following is not None else turn["start_ms"]
        turn["end_ms"] = max(end, turn["start_ms"])

    return turns


# Its output is wording for the agent, not a result.
_NOT_RESULTS = {"end_call"}


def build_tool_results(payload: dict) -> list[dict[str, Any]]:
    """What each tool returned, and the turn it came after (-1 before any).

    Arguments are left out: they can hold a caller's security code.
    """

    from apps.interactions.services.postcall.enrichment import redact_value

    results: list[dict[str, Any]] = []
    turn = -1
    for item in payload.get("history") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "function_call_output":
            name = str(item.get("name") or "tool")
            if name not in _NOT_RESULTS:
                result = redact_value(str(item.get("output") or ""))
                results.append({"after_turn": turn, "name": name, "result": result})
        elif _text(item):
            turn += 1

    return results


def _place_evidence(evidence: list[dict], turns: list[dict]) -> list[dict]:
    by_index = {turn["index"]: turn for turn in turns}
    placed = []
    for item in evidence:
        turn = by_index[item["turn"]]
        placed.append({**item, "start_ms": turn["start_ms"], "end_ms": turn["end_ms"]})

    return placed


async def _interaction(*, interaction_id, organisation_id) -> Interaction:
    row = await (
        Interaction.objects.filter(pk=interaction_id, organisation_id=organisation_id)
        .select_related("organisation")
        .afirst()
    )
    if row is None:
        raise NotFoundError("Interaction not found.")

    return row


async def _transcript_payload(interaction: Interaction) -> dict:
    from apps.interactions.services.transcripts.artifacts import get_transcript_payload

    row = await (
        CallTranscript.objects.filter(interaction=interaction)
        .exclude(status=CallTranscript.Status.PURGED)
        .order_by("-created_at")
        .afirst()
    )
    if row is None:
        return {}

    return await get_transcript_payload(transcript=row)


async def _events(interaction: Interaction) -> list[dict]:
    return [
        {"occurred_at": event.occurred_at, "payload": event.payload or {}}
        async for event in InteractionEvent.objects.filter(
            interaction=interaction
        ).order_by("occurred_at", "received_at")[:200]
        if isinstance(event.payload, dict)
    ]


# A code typed on the keypad does not show in the turns.
_PASSED = "passed, though the turns may not show it"
_NO_CHECK = (
    "none recorded by our own checker, which does not mean one failed. The business's "
    "own tools may have confirmed the person: judge from the turns and tool results"
)


def _context(interaction: Interaction) -> dict:
    return {
        "channel": interaction.channel,
        "direction": interaction.direction,
        "disposition_code": interaction.disposition_code or "",
        "date": interaction.started_at.date() if interaction.started_at else None,
        "identity_check": _PASSED if interaction.customer_verified else _NO_CHECK,
        "handled_by": "a person" if is_direct_call(interaction) else "the AI agent",
    }


@atomic_core
def _store_final(
    interaction: Interaction, result: GradeResult, evidence: list[dict]
) -> QualityEvaluation:
    cost = estimate_cost_usd(
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        model=result.model_name,
    )

    row = (
        QualityEvaluation.objects.select_for_update()
        .filter(interaction=interaction, rubric_key=RUBRIC_KEY)
        .first()
    )
    if row is None:
        row = QualityEvaluation(
            organisation_id=interaction.organisation_id,
            interaction=interaction,
            rubric_key=RUBRIC_KEY,
            attempts=0,
        )

    row.status = QualityEvaluation.Status.FINAL
    row.total_score = result.total_score
    row.score_breakdown = result.scores
    row.evidence = evidence
    row.failure_reason = ""
    row.attempts = (row.attempts or 0) + 1
    row.graded_at = timezone.now()
    row.model_name = result.model_name
    row.prompt_version = result.prompt_version
    row.latency_ms = result.latency_ms
    row.input_tokens = result.input_tokens
    row.output_tokens = result.output_tokens
    row.cost_usd = Decimal(str(cost)) if cost is not None else None
    row.save()

    return row


@atomic_core
def _store_failed(
    interaction: Interaction, reason: str, model_name: str
) -> QualityEvaluation:
    row = (
        QualityEvaluation.objects.select_for_update()
        .filter(interaction=interaction, rubric_key=RUBRIC_KEY)
        .first()
    )
    if row is None:
        row = QualityEvaluation(
            organisation_id=interaction.organisation_id,
            interaction=interaction,
            rubric_key=RUBRIC_KEY,
            attempts=0,
        )

    if row.status == QualityEvaluation.Status.FINAL:
        return row

    row.status = QualityEvaluation.Status.FAILED
    row.total_score = None
    row.score_breakdown = {}
    row.evidence = []
    row.failure_reason = reason[:200]
    row.attempts = (row.attempts or 0) + 1
    row.model_name = model_name
    row.save()

    return row


async def _observe(interaction: Interaction, properties: dict) -> None:
    base = {
        "organisation_id": str(interaction.organisation_id),
        "interaction_id": str(interaction.id),
        "rubric_key": RUBRIC_KEY,
    }

    await capture_event("quality_graded", base | properties)
    await record_langsmith_run(
        name="postcall_quality_grade", metadata=base | properties
    )


async def grade_interaction(*, interaction_id, organisation_id) -> dict:
    """Score a finished conversation against the quality rubric.

    A conversation is graded once. A failure is saved with its reason and an
    attempt count, and ``retryable`` says whether trying again could help.
    """

    interaction = await _interaction(
        interaction_id=interaction_id, organisation_id=organisation_id
    )
    existing = await QualityEvaluation.objects.filter(
        interaction=interaction,
        rubric_key=RUBRIC_KEY,
        status=QualityEvaluation.Status.FINAL,
    ).afirst()
    if existing is not None:
        return {
            "status": "final",
            "evaluation_id": str(existing.id),
            "total_score": existing.total_score,
        }

    origin = interaction.started_at or interaction.created_at
    payload = await _transcript_payload(interaction)
    turns = build_turns(
        payload=payload,
        events=await _events(interaction),
        origin=origin,
        ended=interaction.ended_at,
    )

    grader = QualityGrader()

    try:
        if not grader.available:
            raise GradingFailed("llm_unconfigured")
        async with ai_job(
            "quality_grading", organisation_id=interaction.organisation_id
        ):
            result = await grader.grade(
                turns=turns,
                context=_context(interaction),
                tool_results=build_tool_results(payload),
            )
    except (LlmUnavailable, GradingFailed) as exc:
        reason = (
            exc.reason if isinstance(exc, GradingFailed) else f"llm_unavailable: {exc}"
        )
        row = await _store_failed(interaction, reason, grader.model_name)
        retryable = reason not in _NOT_AUTO_RETRIED

        logger.warning(
            "quality grade failed interaction=%s reason=%s attempts=%s",
            interaction.id,
            reason,
            row.attempts,
        )

        await _observe(
            interaction, {"status": "failed", "reason": reason, "retryable": retryable}
        )

        return {
            "status": "failed",
            "evaluation_id": str(row.id),
            "reason": reason,
            "retryable": retryable,
        }

    row = await _store_final(
        interaction, result, _place_evidence(result.evidence, turns)
    )
    logger.info(
        "quality grade interaction=%s total=%s model=%s latency_ms=%s "
        "input_tokens=%s output_tokens=%s cost_usd=%s",
        interaction.id,
        result.total_score,
        result.model_name,
        result.latency_ms,
        result.input_tokens,
        result.output_tokens,
        row.cost_usd,
    )

    await _observe(
        interaction,
        {
            "status": "final",
            "model": result.model_name,
            "total_score": result.total_score,
            "latency_ms": result.latency_ms,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "cost_usd": float(row.cost_usd) if row.cost_usd is not None else None,
        },
    )

    return {
        "status": "final",
        "evaluation_id": str(row.id),
        "total_score": row.total_score,
    }
