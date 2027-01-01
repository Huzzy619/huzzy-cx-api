"""What AI work costs us, and what we send so that it costs less."""

from decimal import Decimal

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from apps.ai_core import caching, chat, prices, usage
from apps.ai_core.models import AiUsage
from apps.ai_core.transcript import conversation_text

pytestmark = pytest.mark.unit

USED = {
    "input_tokens": 1_000_000,
    "output_tokens": 100_000,
    "total_tokens": 1_100_000,
    "input_token_details": {"cache_read": 800_000, "ephemeral_5m_input_tokens": 0},
}


def test_repeated_tokens_are_priced_lower():
    counts = {"input_tokens": 1_000_000, "output_tokens": 100_000}
    full = prices.cost_usd("claude-sonnet-5-5", **counts)
    repeated = prices.cost_usd("claude-sonnet-5-5", **counts, cached_tokens=800_000)
    assert full == Decimal("3.0")
    assert repeated == Decimal("1.48")
    assert prices.cost_usd("a-new-model", **counts) is None


@pytest.mark.django_db(transaction=True)
async def test_a_job_records_what_its_model_calls_used():
    reply = AIMessage(
        content="ok",
        usage_metadata=USED,
        response_metadata={"model_name": "claude-sonnet-5-5"},
    )

    model = FakeMessagesListChatModel(responses=[reply])

    async with usage.ai_job("call_summary") as used:
        await model.ainvoke("hello")

    assert usage.total_tokens(used) == 1_100_000
    row = await AiUsage.objects.aget()
    assert (row.job, row.model) == ("call_summary", "claude-sonnet-5-5")
    assert (row.input_tokens, row.cached_tokens) == (1_000_000, 800_000)
    assert row.cost_usd == Decimal("1.48")


async def test_failing_to_record_never_breaks_the_work(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("no prices")

    monkeypatch.setattr(usage, "cost_usd", broken)
    await usage.record("call_summary", {"claude-sonnet-5-5": USED})


def test_a_long_call_keeps_its_start_and_its_end():
    timeline = [{"payload": {"text": f"line {n} " + "x" * 50}} for n in range(2000)]
    text = conversation_text(timeline, max_chars=3000)
    assert "line 0 " in text and "line 1999 " in text and "left out" in text
    assert len(text) < 3100
    assert conversation_text([{"event_type": "call.ended"}]) == "[call.ended]"


def test_small_jobs_use_the_small_model_when_one_is_set(settings):
    settings.AI_MODEL, settings.AI_MODEL_SMALL = "openai:big", ""
    assert chat.small_model_name() == "openai:big"
    settings.AI_MODEL_SMALL = "anthropic:claude-haiku-5-5"
    assert chat.small_model_name() == "anthropic:claude-haiku-5-5"


@pytest.mark.parametrize(
    ("model", "effort"),
    [
        ("anthropic:claude-haiku-5-5", "low"),
        ("openai:gpt-6-luna", "low"),
        ("openai:gpt-4o-mini", None),
        ("anthropic:claude-sonnet-4-6", None),
    ],
)
def test_effort_goes_only_to_models_that_take_one(settings, model, effort):
    settings.OPENAI_API_KEY = settings.ANTHROPIC_API_KEY = "test"
    built = chat.build_chat_model(model=model, effort="low")
    assert built.reasoning_effort == effort


def test_what_claude_is_sent_has_the_marks_in_the_right_places(settings):
    """The real request body, without sending it."""

    settings.ANTHROPIC_API_KEY = "test"
    model = chat.build_chat_model(model="anthropic:claude-haiku-5-5", effort="low")
    function = {"description": "Look.", "parameters": {"type": "object"}}
    tools = [
        {"type": "function", "function": {"name": name, **function}}
        for name in ("one", "two")
    ]
    bound = model.bind_tools(caching.shared_tools(model, tools))
    body = model._get_request_payload(
        [caching.system_message(model, "Rules.", "You help Ada."), ("human", "hi")],
        **bound.kwargs,
        **caching.conversation_cache(model),
    )

    mark = {"type": "ephemeral"}
    assert ["cache_control" in tool for tool in body["tools"]] == [False, True]
    assert [block.get("cache_control") for block in body["system"]] == [mark, None]
    assert body["cache_control"] == mark
    assert body["output_config"]["effort"] == "low"
