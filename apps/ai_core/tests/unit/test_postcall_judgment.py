"""Unit tests for post-call Jev judgments and hybrid summarizer."""

import pytest
from django.test import override_settings

from apps.ai_core import PostCallSummarizer, deterministic_summary
from apps.ai_core.decisions import decide_postcall_outcome

pytestmark = pytest.mark.unit


class _ChoiceAnswer:
    def __init__(self, choice: str, confidence: float) -> None:
        self.choice = choice
        self.confidence = confidence


class _NoulAnswer:
    def __init__(self, noul: float) -> None:
        self.noul = noul


class _Response:
    def __init__(self, answers: dict) -> None:
        self.answers = answers


class _Client:
    def __init__(self, answers: dict) -> None:
        self._answers = answers

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> None:
        return None

    async def system_one(self, **kwargs):
        return _Response(self._answers)


@override_settings(JEV_ENABLED=False, TYPESAFE_API_KEY="")
async def test_postcall_judgment_disabled_is_neutral():
    judgment = await decide_postcall_outcome(
        timeline=[{"event": "call.ended"}],
        disposition_code="resolved",
    )
    assert judgment.sentiment == "neutral"
    assert judgment.needs_followup is False
    assert judgment.source == "disabled"


@override_settings(
    JEV_ENABLED=True,
    TYPESAFE_API_KEY="present",
    JEV_CONFIDENCE_THRESHOLD=0.7,
)
async def test_postcall_judgment_composes_sentiment_and_followup(monkeypatch):
    monkeypatch.setattr(
        "apps.ai_core.decisions.get_jev_client",
        lambda: _Client(
            {
                "sentiment": _ChoiceAnswer("negative", 0.88),
                "needs_followup": _NoulAnswer(0.91),
                "followup_kind": _ChoiceAnswer("callback", 0.86),
            }
        ),
    )
    judgment = await decide_postcall_outcome(
        timeline=[{"event_type": "agent.said", "text": "I am furious about this fee"}],
        disposition_code="callback_requested",
        disposition_notes="Customer wants a call tomorrow",
    )
    assert judgment.sentiment == "negative"
    assert judgment.needs_followup is True
    assert judgment.followup_kind == "callback"
    assert "callback" in judgment.followup_note.lower()
    assert judgment.source == "jev"


@override_settings(
    JEV_ENABLED=True,
    TYPESAFE_API_KEY="present",
    JEV_CONFIDENCE_THRESHOLD=0.7,
)
async def test_postcall_judgment_fail_open_on_error(monkeypatch):
    def explode():
        raise RuntimeError("down")

    monkeypatch.setattr("apps.ai_core.decisions.get_jev_client", explode)
    judgment = await decide_postcall_outcome(timeline=[])
    assert judgment.source == "jev_miss"
    assert judgment.sentiment == "neutral"


@override_settings(
    JEV_ENABLED=True,
    TYPESAFE_API_KEY="present",
    JEV_CONFIDENCE_THRESHOLD=0.7,
    AI_MODEL="openai:test-model",
    OPENAI_API_KEY="test-key",
)
async def test_summarizer_uses_prose_llm_and_jev(monkeypatch):
    class _FakeMessage:
        content = "Caller disputed a fee and was promised a callback."

    class _FakeChatModel:
        async def ainvoke(self, messages):  # noqa: ARG002
            return _FakeMessage()

    monkeypatch.setattr(
        "apps.ai_core.postcall_summary.build_chat_model",
        lambda **kwargs: _FakeChatModel(),  # noqa: ARG005
    )
    monkeypatch.setattr(
        "apps.ai_core.decisions.get_jev_client",
        lambda: _Client(
            {
                "sentiment": _ChoiceAnswer("negative", 0.9),
                "needs_followup": _NoulAnswer(0.95),
                "followup_kind": _ChoiceAnswer("callback", 0.9),
            }
        ),
    )

    result = await PostCallSummarizer().summarize(
        organisation_id="org",
        timeline=[{"event_type": "call.ended"}],
        direction="inbound",
        disposition_code="callback_requested",
        has_human_handoff=False,
    )
    assert "callback" in result.summary.lower() or "fee" in result.summary.lower()
    assert result.structured_outcome["sentiment"] == "negative"
    assert result.structured_outcome["needs_followup"] is True
    assert result.structured_outcome["judgment_source"] == "jev"
    assert result.model_name == "openai:test-model"


def test_deterministic_summary_includes_judgment_metadata():
    result = deterministic_summary(
        direction="inbound",
        disposition_code="callback_requested",
        duration_seconds=42,
        has_human_handoff=True,
    )
    assert result.structured_outcome["judgment_source"] == "deterministic"
    assert result.structured_outcome["needs_followup"] is True
    assert "followup_kind" in result.structured_outcome
