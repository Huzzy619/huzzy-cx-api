"""The service-v1 grader: rubric in the prompt, strict parsing, no placeholders."""

import json

import pytest
from django.test import override_settings

from apps.ai_core.chat import LlmUnavailable
from apps.ai_core.quality_grader import (
    DIMENSIONS,
    RUBRIC_KEY,
    GradingFailed,
    QualityGrader,
)

pytestmark = pytest.mark.unit

MODEL = dict(
    AI_MODEL="openai:test-model",
    AI_MODEL_AFTER_CALL="",
    OPENAI_API_KEY="test-key",
)

TURNS = [
    {"index": 0, "speaker": "agent", "text": "Hello, Kora Bank.", "start_ms": 0},
    {
        "index": 1,
        "speaker": "customer",
        "text": "My card was blocked.",
        "start_ms": 4000,
    },
    {"index": 2, "speaker": "agent", "text": "Sorry, let me check.", "start_ms": 9000},
]


def _answer(**overrides):
    body = {
        "dimensions": {
            label: {
                "score": 15,
                "evidence": [{"turn": 1, "note": f"{label} seen here"}],
            }
            for label in DIMENSIONS
        }
    }

    body["dimensions"].update(overrides)
    return json.dumps(body)


class _Message:
    def __init__(self, content):
        self.content = content
        self.usage_metadata = {"input_tokens": 900, "output_tokens": 120}


def _stub(monkeypatch, content, seen=None):
    class _Model:
        async def ainvoke(self, messages):
            if seen is not None:
                seen.extend(messages)
            return _Message(content)

    monkeypatch.setattr(
        "apps.ai_core.quality_grader.build_chat_model",
        lambda **kwargs: _Model(),  # noqa: ARG005
    )


def test_rubric_has_the_five_shipped_dimension_keys():
    assert RUBRIC_KEY == "service-v1"
    assert list(DIMENSIONS) == [
        "Accuracy",
        "Empathy & tone",
        "Greeting & ID&V",
        "Policy compliance",
        "Understanding need",
    ]


@override_settings(**MODEL)
async def test_grader_sends_the_rubric_and_parses_scores_and_evidence(monkeypatch):
    seen: list = []
    _stub(monkeypatch, "```json\n" + _answer() + "\n```", seen)

    result = await QualityGrader().grade(turns=TURNS, context={"channel": "voice"})

    prompt = "\n".join(str(message.content) for message in seen)
    for label in DIMENSIONS:
        assert label in prompt

    assert "My card was blocked." in prompt
    assert result.scores == dict.fromkeys(DIMENSIONS, 15)
    assert result.total_score == 75
    assert len(result.evidence) == 5
    first = result.evidence[0]
    assert first["dimension"] == "Accuracy"
    assert first["turn"] == 1
    assert first["note"] == "Accuracy seen here"
    assert result.model_name == "openai:test-model"
    assert result.input_tokens == 900
    assert result.output_tokens == 120
    assert result.latency_ms >= 0


@override_settings(**MODEL)
@pytest.mark.parametrize(
    "bad",
    [
        "not json at all",
        json.dumps({"dimensions": {"Accuracy": {"score": 10, "evidence": []}}}),
        _answer(Accuracy={"score": 27, "evidence": []}),
        _answer(Accuracy={"score": "high", "evidence": []}),
        _answer(Accuracy={"score": 10, "evidence": [{"turn": 99, "note": "x"}]}),
    ],
)
async def test_invalid_answers_fail_instead_of_writing_a_placeholder(monkeypatch, bad):
    _stub(monkeypatch, bad)

    with pytest.raises(GradingFailed):
        await QualityGrader().grade(turns=TURNS, context={})


@override_settings(AI_MODEL="", OPENAI_API_KEY="")
async def test_unconfigured_model_is_unavailable():
    with pytest.raises(LlmUnavailable):
        await QualityGrader().grade(turns=TURNS, context={})


@override_settings(**MODEL)
async def test_no_turns_fails():
    with pytest.raises(GradingFailed, match="no_conversation_text"):
        await QualityGrader().grade(turns=[], context={})


@override_settings(**MODEL)
async def test_tool_results_are_shown_after_the_turn_they_followed(monkeypatch):
    seen: list = []
    _stub(monkeypatch, _answer(), seen)

    await QualityGrader().grade(
        turns=TURNS,
        context={},
        tool_results=[{"after_turn": 1, "name": "freezeCard", "result": "frozen"}],
    )

    lines = str(seen[-1].content).split("\n")
    at = lines.index("(tool) freezeCard: frozen")
    assert lines[at - 1].startswith("[1]")
    assert lines[at + 1].startswith("[2]")


@override_settings(**MODEL)
async def test_a_whole_knowledge_result_is_shown_and_a_cut_one_says_so(monkeypatch):
    seen: list = []
    _stub(monkeypatch, _answer(), seen)
    results = [
        {"after_turn": 1, "name": "search", "result": "x" * 3400 + " Lekki 10-14"},
        {"after_turn": 1, "name": "search", "result": "y" * 9000},
    ]
    await QualityGrader().grade(turns=TURNS, context={}, tool_results=results)

    shown = str(seen[-1].content)
    assert "Lekki 10-14" in shown
    assert "y [there was more, not shown here]" in shown
