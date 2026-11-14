"""Provider-neutral post-call AI enrichment.

The control plane talks to an OpenAI-compatible chat endpoint for post-call
summaries. When no model is configured the platform falls back to a strictly
deterministic summary so a completed call never depends on AI being up. The
model is never used to authorise anything: summaries are reviewable and
labelled with the prompt version they were produced with.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

import httpx
from django.conf import settings

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = (
    "You summarise contact-centre voice calls. You are given the call timeline, "
    "the disposition and, when present, a human note. Produce a JSON object "
    "with keys: summary (a concise paragraph a busy supervisor can read in "
    "seconds), sentiment (one of positive|neutral|negative, based only on the "
    "recorded events), needs_followup (boolean), followup_note (string, empty "
    "if none). Never invent events or facts that are not in the input. Do not "
    "repeat provided text verbatim. Output only JSON."
)


class LlmUnavailable(RuntimeError):
    """Raised when no AI provider is configured or the call fails."""


@dataclass(frozen=True)
class SummaryResult:
    summary: str
    structured_outcome: dict[str, Any]
    model_name: str
    prompt_version: str


class PostCallSummarizer:
    def __init__(self) -> None:
        self._base_url = getattr(settings, "AI_BASE_URL", "") or ""
        self._model = getattr(settings, "AI_MODEL", "") or ""
        self._api_key = getattr(settings, "AI_API_KEY", "") or ""
        self._prompt_version = (
            getattr(settings, "AI_SUMMARY_PROMPT_VERSION", "") or "v1"
        )

    @property
    def available(self) -> bool:
        return bool(self._base_url and self._model)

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

        payload = {
            "timeline": timeline[:60],
            "direction": direction,
            "disposition_code": disposition_code,
            "disposition_notes": disposition_notes[:2000],
            "has_human_handoff": has_human_handoff,
        }
        messages = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(payload)},
        ]
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.post(
                    f"{self._base_url.rstrip('/')}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": self._model,
                        "temperature": 0.2,
                        "response_format": {"type": "json_object"},
                        "messages": messages,
                    },
                )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            structured = json.loads(content)
        except (httpx.HTTPError, KeyError, IndexError, json.JSONDecodeError) as exc:
            logger.warning("Post-call summary LLM failed: %s", exc)
            raise LlmUnavailable("AI provider failed.") from exc

        if not isinstance(structured, dict):
            raise LlmUnavailable("AI provider returned non-object JSON.")

        summary_text = str(structured.get("summary") or "").strip()
        if not summary_text:
            raise LlmUnavailable("AI provider returned an empty summary.")

        return SummaryResult(
            summary=summary_text,
            structured_outcome=structured,
            model_name=self._model,
            prompt_version=self._prompt_version,
        )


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
    structured = {
        "sentiment": "neutral",
        "needs_followup": bool(disposition_code),
        "followup_note": (
            "Review the recorded disposition."
            if disposition_code
            else "No disposition recorded; confirm no follow-up is needed."
        ),
    }
    return SummaryResult(
        summary=" ".join(parts),
        structured_outcome=structured,
        model_name="none",
        prompt_version="deterministic-v1",
    )