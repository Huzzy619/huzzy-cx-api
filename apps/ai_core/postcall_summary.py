"""Hybrid post-call enrichment: chat-model prose + Jev structured judgments.

When no model is configured the platform falls back to a deterministic
summary so a completed call never depends on AI being up. Judgments fail
open to neutral defaults.
"""

import logging
import re
from dataclasses import dataclass
from typing import Any

from apps.ai_core.chat import (
    LlmUnavailable,
    after_call_model_name,
    build_chat_model,
    chat_model_configured,
    message_text,
)
from apps.ai_core.decisions import decide_postcall_outcome
from apps.ai_core.transcript import conversation_text
from apps.ai_core.usage import ai_job
from apps.common.db import release_db_connection

logger = logging.getLogger(__name__)

_PROMPT_VERSION = "v5-calls-and-chats"

_SYSTEM_PROMPT = (
    "You summarise contact-centre phone calls and text chats for a busy supervisor. "
    "Go by the channel, and never call a text chat a call. "
    "Write one concise paragraph based only on the provided timeline and "
    "disposition. Never invent events or facts. "
    "Output plain text only — no JSON, markdown headings, or bullet lists. "
    "After the paragraph add exactly two more lines for the agent who speaks to this "
    "customer next:\n"
    "Topic: what it was about in two to five general words, with no names, numbers, "
    "amounts or personal details, for example 'card delivery'. Write 'none' if the "
    "customer said nothing meaningful.\n"
    "Memory: one or two sentences on what the customer wanted, what was done or "
    "promised, and what is still open. Never include codes, PINs, passwords, or card, "
    "account or phone numbers."
)
_MEMORY_LINES = re.compile(
    r"\n\s*\**topic:\**\s*(?P<topic>[^\n]*)\n\s*\**memory:\**\s*(?P<note>.*)\Z",
    re.IGNORECASE | re.DOTALL,
)

_FOLLOWUP_NOTES = {
    "none": "",
    "review_disposition": "Read the summary and decide the next step.",
    "callback": "Schedule or confirm a callback with the customer.",
    "supervisor_review": "Escalate to a supervisor for review.",
}


@dataclass(frozen=True)
class SummaryResult:
    summary: str
    structured_outcome: dict[str, Any]
    model_name: str
    prompt_version: str
    memory_topic: str = ""
    memory_note: str = ""


class PostCallSummarizer:
    def __init__(self) -> None:
        self._model = after_call_model_name()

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
        channel: str = "voice",
    ) -> SummaryResult:
        if not self.available:
            raise LlmUnavailable("No AI provider configured.")

        async with ai_job("call_summary", organisation_id=organisation_id):
            written = await self._generate_summary(
                timeline=timeline,
                direction=direction,
                disposition_code=disposition_code,
                disposition_notes=disposition_notes,
                has_human_handoff=has_human_handoff,
                channel=channel,
            )

        summary_text, topic, note = split_memory(written)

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
            memory_topic=topic,
            memory_note=note,
        )

    async def _generate_summary(
        self,
        *,
        timeline: list[dict[str, Any]],
        direction: str,
        disposition_code: str,
        disposition_notes: str,
        has_human_handoff: bool,
        channel: str,
    ) -> str:
        facts = [
            f"Channel: {channel}",
            f"Direction: {direction}",
            f"Disposition: {disposition_code or 'none recorded'}",
            f"Handed to a person: {'yes' if has_human_handoff else 'no'}",
        ]

        if disposition_notes:
            facts.append(f"Disposition notes: {disposition_notes[:2000]}")

        call = "\n".join([*facts, "", "Timeline:", conversation_text(timeline)])

        try:
            from langchain_core.messages import HumanMessage, SystemMessage

            llm = build_chat_model(
                model=self._model, temperature=0.2, timeout=30, effort="low"
            )
            await release_db_connection()

            response = await llm.ainvoke(
                [
                    SystemMessage(content=_SYSTEM_PROMPT),
                    HumanMessage(content=call),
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


def split_memory(written: str) -> tuple[str, str, str]:
    """The paragraph for staff, then the topic and note for the next agent.

    A topic may be seen before an identity check, so one holding a digit is
    dropped, and without a topic there is nothing to remember.
    """

    from apps.customers.services.memory import hide_numbers

    found = _MEMORY_LINES.search(f"\n{written}")
    if found is None:
        return written.strip(), "", ""

    paragraph = f"\n{written}"[: found.start()].strip()
    topic = found["topic"].strip().strip(".'\"*")
    if topic.lower() in {"", "none"} or len(topic) > 80 or re.search(r"\d", topic):
        topic = ""

    note = hide_numbers(" ".join(found["note"].split()))[:600] if topic else ""
    return paragraph or written.strip(), topic, note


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
