"""The card's words: a model writes the headline, summary, drivers and
actions from the detector's figures and evidence (ASK-DI-20, 21).

Every figure it writes must be in those figures; when one isn't, or no
model can be used, the card keeps the detector's own plain words. Severity
always stays the detector's.
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field

from apps.ai_core.chat import structured_model
from apps.ai_core.usage import ai_job
from apps.assistant.insights.candidate import Candidate
from apps.assistant.llm import default_model
from apps.assistant.tools import grounding

logger = logging.getLogger(__name__)

SYSTEM = """You write one card of a contact centre's daily insights.
You get a finding as JSON: what changed, the usual value, and evidence.
Write for a busy manager, in plain words.
- headline: at most 70 characters, what changed.
- summary: one or two sentences with the key figures and comparison.
- drivers: up to 3 likely drivers, only from the evidence given. Use careful
  words ("likely", "coincides with"); never claim a cause the evidence
  doesn't show. No evidence: no drivers.
- actions: up to 2 next steps, each with a question the manager could ask.
Use only numbers that appear in the JSON. Don't invent names or numbers."""


class Driver(BaseModel):
    text: str = Field(max_length=200)


class Action(BaseModel):
    text: str = Field(max_length=100)
    question: str = Field(max_length=200)


class CardText(BaseModel):
    headline: str = Field(max_length=90)
    summary: str = Field(max_length=500)
    drivers: list[Driver] = Field(default_factory=list, max_length=3)
    actions: list[Action] = Field(default_factory=list, max_length=2)


def plain(candidate: Candidate) -> dict:
    """The detector's own words, always grounded."""

    return {
        "headline": candidate.headline[:120],
        "summary": candidate.summary,
        "drivers": [d for d in candidate.drivers if d.get("text")],
        "actions": candidate.actions,
    }


def _finding(candidate: Candidate) -> str:
    return json.dumps(
        {
            "kind": candidate.kind,
            "plain_headline": candidate.headline,
            "plain_summary": candidate.summary,
            "figures": candidate.figures,
            "evidence": [d.get("text") for d in candidate.drivers if d.get("text")],
            "suggested": [a["text"] for a in candidate.actions],
        },
        default=str,
    )


@dataclass
class Explained:
    text: dict
    explained: bool
    tokens: int = 0


def _tokens(raw: Any) -> int:
    usage = getattr(raw, "usage_metadata", None) or {}
    return int(usage.get("total_tokens") or 0)


@ai_job("insight")
async def explain(
    candidate: Candidate, *, model_factory: Callable[[], Any] | None = None
) -> Explained:
    """The card's words, whether a model wrote them, and the tokens used."""

    # Imported here: LangChain is slow to load (common/tests/test_startup_imports.py).
    from langchain_core.messages import HumanMessage, SystemMessage

    finding = _finding(candidate)

    try:
        model = structured_model(
            (model_factory or default_model)(), CardText, include_raw=True
        )
        reply = await model.ainvoke(
            [SystemMessage(content=SYSTEM), HumanMessage(content=finding)]
        )
    except Exception:
        logger.warning("Insight explanation failed", exc_info=True)
        return Explained(plain(candidate), False)

    tokens = _tokens(reply.get("raw")) if isinstance(reply, dict) else 0
    written = reply.get("parsed") if isinstance(reply, dict) else reply
    if not isinstance(written, CardText):
        return Explained(plain(candidate), False, tokens)

    text = " ".join(
        [written.headline, written.summary]
        + [d.text for d in written.drivers]
        + [a.text for a in written.actions]
    )

    missing = grounding.ungrounded(text, [finding])
    if missing:
        logger.info(
            "Insight card had ungrounded figures; kept the plain words",
            extra={"kind": candidate.kind, "figures": missing},
        )
        return Explained(plain(candidate), False, tokens)

    evidence = [d.get("evidence") for d in candidate.drivers]
    text = {
        "headline": written.headline[:120],
        "summary": written.summary,
        "drivers": [
            {"text": d.text, "evidence": evidence[i] if i < len(evidence) else None}
            for i, d in enumerate(written.drivers)
        ],
        # A drafted plan only from what the detector suggested (ASK-DI-23).
        "actions": [
            {"text": a.text, "question": a.question}
            | ({"plan": True} if _planned(candidate, a.text) else {})
            for a in written.actions
        ]
        or candidate.actions,
    }

    return Explained(text, True, tokens)


def _planned(candidate: Candidate, text: str) -> bool:
    return any(
        action.get("plan") and action["text"].lower()[:12] in text.lower()
        for action in candidate.actions
    )
