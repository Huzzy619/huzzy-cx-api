"""S29 real grader (INS-40a): rubric scoring in post-call enrichment, model mocked."""

import json
from datetime import timedelta

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.ai_core.quality_grader import DIMENSIONS
from apps.interactions.models import PostCallPipelineJob, QualityEvaluation
from apps.interactions.services.postcall.enrichment import grade_qa
from apps.interactions.services.postcall.grading import grade_interaction
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

MODEL = dict(
    AI_MODEL="openai:test-model", AI_MODEL_AFTER_CALL="", OPENAI_API_KEY="test-key"
)


def _history(start):
    base = start.timestamp()
    return {
        "history": [
            {
                "role": "assistant",
                "content": ["Hello, Kora Bank."],
                "created_at": base + 1,
            },
            {
                "role": "user",
                "content": ["My card ending 4242424242 was blocked."],
                "created_at": base + 6,
            },
            {
                "role": "assistant",
                "content": ["Let me check that."],
                "created_at": base + 21,
            },
        ]
    }


def _answer(score=15, turn=1):
    return json.dumps(
        {
            "dimensions": {
                label: {"score": score, "evidence": [{"turn": turn, "note": "seen"}]}
                for label in DIMENSIONS
            }
        }
    )


class _Message:
    def __init__(self, content):
        self.content = content
        self.usage_metadata = {"input_tokens": 1000, "output_tokens": 200}


def _model(monkeypatch, *answers, calls=None):
    queue = list(answers)

    class _Model:
        async def ainvoke(self, messages):
            if calls is not None:
                calls.append(messages)

            answer = queue.pop(0) if len(queue) > 1 else queue[0]
            if isinstance(answer, Exception):
                raise answer

            return _Message(answer)

    monkeypatch.setattr(
        "apps.ai_core.quality_grader.build_chat_model",
        lambda **kwargs: _Model(),  # noqa: ARG005
    )


@pytest.fixture
def finished(interaction):
    start = timezone.now() - timedelta(minutes=5)
    interaction.started_at = start
    interaction.ended_at = start + timedelta(seconds=40)
    interaction.save(update_fields=["started_at", "ended_at"])

    return interaction


@pytest.fixture
def transcript(monkeypatch, finished):
    payload = _history(finished.started_at)

    async def _payload(_interaction):
        return payload

    monkeypatch.setattr(
        "apps.interactions.services.postcall.grading._transcript_payload", _payload
    )

    return payload


async def _grade(interaction):
    return await grade_interaction(
        interaction_id=interaction.id, organisation_id=interaction.organisation_id
    )


@override_settings(
    **MODEL, AI_PRICE_INPUT_PER_MTOK_USD=0.15, AI_PRICE_OUTPUT_PER_MTOK_USD=0.6
)
async def test_grade_persists_final_scores_with_valid_evidence(
    monkeypatch, finished, transcript
):
    calls: list = []
    _model(monkeypatch, _answer(score=15, turn=1), calls=calls)

    result = await _grade(finished)

    assert result["status"] == "final"
    row = await QualityEvaluation.objects.aget(interaction=finished)
    assert row.rubric_key == "service-v1"
    assert row.status == "final"
    assert set(row.score_breakdown) == set(DIMENSIONS)
    assert row.total_score == 75
    assert len(row.evidence) == 5
    duration_ms = 40_000
    for item in row.evidence:
        assert item["dimension"] in DIMENSIONS
        assert item["turn"] == 1
        assert 0 <= item["start_ms"] <= item["end_ms"] <= duration_ms

    assert row.evidence[0]["start_ms"] == 6000
    assert row.evidence[0]["end_ms"] == 21000
    assert row.input_tokens == 1000 and row.output_tokens == 200
    assert row.latency_ms is not None
    assert float(row.cost_usd) == pytest.approx(0.00027)
    assert row.model_name == "openai:test-model"
    prompt = str(calls[0][1].content)
    assert "4242424242" not in prompt  # card numbers are redacted before the model
    assert await QualityEvaluation.objects.filter(rubric_key="stub").acount() == 0


@override_settings(**MODEL)
async def test_final_grade_is_not_billed_twice(monkeypatch, finished, transcript):
    calls: list = []
    _model(monkeypatch, _answer(), calls=calls)

    await _grade(finished)
    again = await _grade(finished)

    assert again["status"] == "final"
    assert len(calls) == 1


@override_settings(**MODEL)
async def test_failure_records_reason_and_no_score_then_retry_finalises(
    monkeypatch, finished, transcript
):
    _model(monkeypatch, "I think the agent did fine.", _answer(score=10))

    failed = await _grade(finished)

    assert failed == {
        "status": "failed",
        "evaluation_id": failed["evaluation_id"],
        "reason": "invalid_json",
        "retryable": True,
    }

    row = await QualityEvaluation.objects.aget(interaction=finished)
    assert row.status == "failed"
    assert row.total_score is None
    assert row.score_breakdown == {}
    assert row.failure_reason == "invalid_json"
    assert row.attempts == 1

    retried = await _grade(finished)

    assert retried["status"] == "final"
    row = await QualityEvaluation.objects.aget(interaction=finished)
    assert row.status == "final"
    assert row.total_score == 50
    assert row.failure_reason == ""
    assert row.attempts == 2


@override_settings(AI_MODEL="", OPENAI_API_KEY="")
async def test_unconfigured_model_fails_without_auto_retry(finished, transcript):
    result = await _grade(finished)

    assert result["status"] == "failed"
    assert result["reason"] == "llm_unconfigured"
    assert result["retryable"] is False
    row = await QualityEvaluation.objects.aget(interaction=finished)
    assert row.total_score is None


@override_settings(**MODEL)
async def test_conversation_without_text_fails_honestly(monkeypatch, finished):
    async def _empty(_interaction):
        return {}

    monkeypatch.setattr(
        "apps.interactions.services.postcall.grading._transcript_payload", _empty
    )
    _model(monkeypatch, _answer())

    result = await _grade(finished)

    assert result["reason"] == "no_conversation_text"
    assert result["retryable"] is False


@override_settings(**MODEL)
async def test_temporal_qa_stage_grades_for_real(monkeypatch, finished, transcript):
    _model(monkeypatch, _answer(score=18))

    result = await grade_qa(
        interaction_id=finished.id, organisation_id=finished.organisation_id
    )

    assert result["status"] == "final"
    assert result["total_score"] == 90
    job = await PostCallPipelineJob.objects.aget(
        interaction=finished, stage=PostCallPipelineJob.Stage.QA
    )
    assert job.result["status"] == "final"


@override_settings(**MODEL)
async def test_temporal_qa_stage_failure_does_not_mark_the_job_done(
    monkeypatch, finished, transcript
):
    _model(monkeypatch, RuntimeError("provider down"))

    result = await grade_qa(
        interaction_id=finished.id, organisation_id=finished.organisation_id
    )

    assert result["status"] == "failed"
    assert result["reason"].startswith("llm_unavailable")
    assert not await PostCallPipelineJob.objects.filter(
        interaction=finished, stage=PostCallPipelineJob.Stage.QA
    ).aexists()


@override_settings(**MODEL)
def test_celery_summary_queues_grading(monkeypatch, finished, transcript):
    from workers.ai_tasks import generate_interaction_summary

    _model(monkeypatch, _answer(score=12))
    monkeypatch.setattr(
        "apps.ai_core.postcall_summary.PostCallSummarizer.available",
        property(lambda self: False),
    )

    finished.ai_enrichment_status = "pending"
    finished.save(update_fields=["ai_enrichment_status"])

    generate_interaction_summary(str(finished.id))

    row = QualityEvaluation.objects.get(interaction=finished)
    assert row.status == "final"
    assert row.total_score == 60


async def test_second_workspace_cannot_grade_anothers_call(finished):
    from apps.common.exceptions import NotFoundError

    other = await factories.OrganisationFactory.create()

    with pytest.raises(NotFoundError):
        await grade_interaction(interaction_id=finished.id, organisation_id=other.id)


def test_tool_results_never_include_what_the_caller_typed_or_said():
    from apps.interactions.services.postcall.grading import build_tool_results

    results = build_tool_results(
        {
            "history": [
                {"type": "message", "role": "assistant", "content": ["Your code?"]},
                {"type": "message", "role": "user", "content": ["4821"]},
                {
                    "type": "function_call",
                    "name": "verify_caller_identity",
                    "arguments": '{"factor": "4821"}',
                },
                {
                    "type": "function_call_output",
                    "name": "verify_caller_identity",
                    "output": "{'status': 'verified', 'account': '0123456789'}",
                },
                {"type": "function_call_output", "name": "end_call", "output": "Bye"},
            ]
        }
    )

    assert [(r["after_turn"], r["name"]) for r in results] == [
        (1, "verify_caller_identity")
    ]
    assert "verified" in results[0]["result"]
    assert "4821" not in results[0]["result"]
    assert "0123456789" not in results[0]["result"]


@pytest.mark.parametrize("verified", [True, False])
def test_no_kora_check_is_not_reported_as_a_failed_one(verified):
    """The business's own tool may have confirmed the person instead."""

    from apps.interactions.models import Interaction
    from apps.interactions.services.postcall.grading import _context

    context = _context(Interaction(customer_verified=verified))
    assert "customer_passed_identity_check" not in context
    assert context["identity_check"].startswith("passed") is verified
