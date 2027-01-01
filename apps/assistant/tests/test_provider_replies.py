"""Replies shaped the way Claude sends them: a list of blocks, with the
model's thinking ahead of its words."""

import pytest
from langchain_anthropic.chat_models import _format_messages
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from apps.assistant import graph
from apps.assistant.agent import make_agent
from apps.assistant.tests.fakes import (
    ScriptedModel,
    collect,
    run_input,
    running_as,
    scripted_graph,
    stub_agent_figures,
    tool_call,
)

pytestmark = pytest.mark.unit

THINKING = {"type": "thinking", "thinking": "", "signature": "sig-481516"}


def _blocks(text: str) -> AIMessage:
    return AIMessage(content=[THINKING, {"type": "text", "text": text}], id="answer")


def _looked_up(answer: str) -> list:
    call = {"id": "call_1", "name": "analytics_summary", "args": {}}
    return [
        HumanMessage(content="How many calls today?", id="question"),
        AIMessage(content="", tool_calls=[call]),
        ToolMessage(content='{"calls": 12}', tool_call_id="call_1"),
        _blocks(answer),
    ]


def test_the_correction_prompt_works_on_a_model_with_one_system_message():
    messages = [
        SystemMessage(content="Be brief."),
        *_looked_up("40"),
        graph.correction(["40"]),
    ]

    assert [type(m) for m in messages].count(SystemMessage) == 1
    assert "40" in messages[-1].content
    _format_messages(messages, model="claude-sonnet-4-6")


async def test_thinking_blocks_are_not_read_as_figures(monkeypatch):
    stub_agent_figures(monkeypatch)

    model = ScriptedModel(
        responses=[
            tool_call("analytics_by_agent", {"period": "last_30_days"}),
            _blocks("The Billing agent had 40 conversations."),
        ],
        calls=[],
    )

    agent = make_agent(scripted_graph(model))

    with running_as("owner") as run:
        await collect(agent.clone(), run_input("busiest agent?"))

    # The digits in the thinking signature are not an unsupported figure.
    assert len(model.calls) == 2
    assert run.ungrounded is False
