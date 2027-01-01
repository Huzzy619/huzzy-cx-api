"""Claude on a live call: quick replies, and no conversation it would refuse.

No request leaves the machine: the Anthropic client is replaced.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from livekit.agents import llm

from voice_worker.builders.pipeline.specs.anthropic import (
    NOTHING_SAID_SINCE,
    AnthropicLLM,
    end_on_the_caller,
)


def _after_a_busy_line() -> llm.ChatContext:
    """A tool spoke to the caller itself: the agent's words come last."""

    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content="Get me a person.")
    ctx.items.append(
        llm.FunctionCall(call_id="c1", name="request_human_handoff", arguments="{}")
    )

    ctx.items.append(
        llm.FunctionCallOutput(
            call_id="c1", name="request_human_handoff", output="busy", is_error=False
        )
    )

    ctx.add_message(role="assistant", content="Everyone is busy right now.")

    return ctx


def test_a_conversation_ending_on_the_agent_gets_a_caller_turn():
    before = _after_a_busy_line()
    messages, _ = end_on_the_caller(before).to_provider_format(format="anthropic")
    assert messages[-1]["role"] == "user"
    assert messages[-1]["content"][0]["text"] == NOTHING_SAID_SINCE
    assert before.items[-1].role == "assistant"  # the call's own history is untouched


def test_a_conversation_ending_on_the_caller_is_unchanged():
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content="Hello")
    assert end_on_the_caller(ctx) is ctx


@pytest.mark.asyncio
async def test_requests_ask_for_low_effort_and_caching():
    model = AnthropicLLM().create(
        model="claude-sonnet-5-5", api_key="x", caching="ephemeral", max_tokens=4096
    )
    create = AsyncMock(side_effect=RuntimeError("stop before the network"))
    model._client = SimpleNamespace(
        messages=SimpleNamespace(create=create),
        _base_url=SimpleNamespace(netloc=b"test"),
    )
    ctx = _after_a_busy_line()
    ctx.items.insert(0, llm.ChatMessage(role="system", content=["You are Ada."]))
    stream = model.chat(chat_ctx=ctx)

    with pytest.raises(Exception):  # noqa: B017 - only the request matters
        async for _ in stream:
            pass

    sent = create.await_args.kwargs
    assert sent["output_config"] == {"effort": "low"}
    assert sent["max_tokens"] == 4096
    assert sent["messages"][-1]["role"] == "user"
    assert sent["system"][-1]["cache_control"] == {"type": "ephemeral"}
