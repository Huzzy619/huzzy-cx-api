"""Hybrid post-call enrichment: chat-model prose + Jev structured judgments.

When no model is configured the platform falls back to a deterministic
summary so a completed call never depends on AI being up. Judgments fail
open to neutral defaults.
"""

import json
import logging
from dataclasses import dataclass
from typing import Any

from django.conf import settings

from apps.ai_core.chat import (
    LlmUnavailable,
    build_chat_model,
    chat_model_configured,
    message_text,
)
from apps.ai_core.decisions import decide_postcall_outcome
from apps.common.db import release_db_connection

logger = logging.getLogger(__name__)

_PROMPT_VERSION = "v2-hybrid"

_SYSTEM_PROMPT = (
    "You summarise contact-centre voice calls for a busy supervisor. "
    "Write one concise paragraph based only on the provided timeline and "
    "disposition. Never invent events or facts. "
    "Output plain text only — no JSON, markdown headings, or bullet lists."
)

_FOLLOWUP_NOTES = {
    "none": "",
    "review_disposition": "Review the recorded disposition and confirm next steps.",
    "callback": "Schedule or confirm a callback with the customer.",
    "supervisor_review": "Escalate to a supervisor for review.",
}


@dataclass(frozen=True)
class SummaryResult:
    summary: str
    structured_outcome: dict[str, Any]
    model_name: str
    prompt_version: str


class PostCallSummarizer:
    def __init__(self) -> None:
        self._model = str(getattr(settings, "AI_MODEL", "") or "").strip()

    @property
    def available(self) -> bool:
        return chat_model_configured(model=self._model)

    async def summarize(
        self,
        *,
        organisation_id,
        timeline: list[dict[str, Any]],
        direction: str,
        disposition_code: str,
        disposition_notes: str = "",
        has_human_handoff: bool = False,
    ) -> SummaryResult:
        if not self.available:
            raise LlmUnavailable("No AI provider configured.")

        summary_text = await self._generate_summary(
            timeline=timeline,
            direction=direction,
            disposition_code=disposition_code,
            disposition_notes=disposition_notes,
            has_human_handoff=has_human_handoff,
        )
        judgment = await decide_postcall_outcome(
            timeline=timeline,
            direction=direction,
            disposition_code=disposition_code,
            disposition_notes=disposition_notes,
            has_human_handoff=has_human_handoff,
        )
        structured = {
            "sentiment": judgment.sentiment,
            "needs_followup": judgment.needs_followup,
            "followup_note": judgment.followup_note,
            "followup_kind": judgment.followup_kind,
            "judgment_source": judgment.source,
            "judgment_confidence": judgment.confidence,
            "judgment_signals": judgment.signals,
        }
        return SummaryResult(
            summary=summary_text,
            structured_outcome=structured,
            model_name=self._model,
            prompt_version=_PROMPT_VERSION,
        )

    async def _generate_summary(
        self,
        *,
        timeline: list[dict[str, Any]],
        direction: str,
        disposition_code: str,
        disposition_notes: str,
        has_human_handoff: bool,
    ) -> str:
        payload = {
            "timeline": timeline[:60],
            "direction": direction,
            "disposition_code": disposition_code,
            "disposition_notes": disposition_notes[:2000],
            "has_human_handoff": has_human_handoff,
        }
        try:
            from langchain_core.messages import HumanMessage, SystemMessage

            llm = build_chat_model(model=self._model, temperature=0.2, timeout=30)
            await release_db_connection()
            response = await llm.ainvoke(
                [
                    SystemMessage(content=_SYSTEM_PROMPT),
                    HumanMessage(content=json.dumps(payload)),
                ]
            )
            summary_text = message_text(response)
        except LlmUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("Post-call summary LLM failed: %s", exc)
            raise LlmUnavailable("AI provider failed.") from exc

        if not summary_text:
            raise LlmUnavailable("AI provider returned an empty summary.")
        return summary_text


def deterministic_summary(
    *,
    direction: str,
    disposition_code: str,
    duration_seconds: int | None,
    has_human_handoff: bool,
) -> SummaryResult:
    """Honest, rule-based fallback when no AI provider is configured."""

    parts = [f"Voice call ({direction}) completed."]
    if duration_seconds is not None and duration_seconds >= 0:
        parts.append(f"Lasted {duration_seconds} seconds.")
    if disposition_code:
        parts.append(f"Outcome recorded: {disposition_code}.")
    if has_human_handoff:
        parts.append("A human colleague was involved.")
    needs_followup = bool(disposition_code)
    followup_kind = "review_disposition" if needs_followup else "none"
    structured = {
        "sentiment": "neutral",
        "needs_followup": needs_followup,
        "followup_note": _FOLLOWUP_NOTES[followup_kind],
        "followup_kind": followup_kind,
        "judgment_source": "deterministic",
        "judgment_confidence": 0.0,
        "judgment_signals": {},
    }
    return SummaryResult(
        summary=" ".join(parts),
        structured_outcome=structured,
        model_name="none",
        prompt_version="deterministic-v1",
    )
