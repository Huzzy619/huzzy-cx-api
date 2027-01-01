"""Newer Claude models refuse their earlier reasoning once the tools or the
instructions change, so Ask Kora leaves it out from then on."""

import pytest
from langchain_core.messages import AIMessage

from apps.assistant.agent import make_agent
from apps.assistant.graph import RouteDecision
from apps.assistant.tests.fakes import (
    ScriptedModel,
    collect,
    run_input,
    running_as,
    scripted_graph,
)

pytestmark = pytest.mark.unit


def _answer(text):
    return AIMessage(
        content=[
            {"type": "thinking", "thinking": "", "signature": f"signed {text}"},
            {"type": "text", "text": text},
        ]
    )


def _signatures(messages):
    return [
        block["signature"]
        for message in messages
        if isinstance(message.content, list)
        for block in message.content
        if isinstance(block, dict) and block.get("type") == "thinking"
    ]


async def _ask(*areas_per_question):
    decisions = [
        RouteDecision(kind="data", areas=areas) for areas in areas_per_question
    ]

    async def router(messages):  # noqa: ARG001
        return decisions.pop(0)

    replies = [_answer(f"answer {n}") for n in range(len(areas_per_question))]
    model = ScriptedModel(responses=replies, calls=[])
    agent = make_agent(scripted_graph(model, router=router))

    with running_as("owner"):
        # The same words each time: they also help choose the tools.
        for _ in areas_per_question:
            await collect(agent.clone(), run_input("question"))

    return model.calls


async def test_reasoning_goes_back_while_nothing_changed():
    calls = await _ask(["team"], ["team"])
    assert _signatures(calls[1]) == ["signed answer 0"]


async def test_reasoning_from_before_new_tools_is_left_out():
    calls = await _ask(["team"], ["account"], ["account"])
    assert _signatures(calls[1]) == []
    # The answer itself stays, and reasoning since the change goes back.
    assert "answer 0" in str([m.content for m in calls[2]])
    assert _signatures(calls[2]) == ["signed answer 1"]


def test_an_area_the_router_made_up_is_ignored():
    decision = RouteDecision(kind="data", areas=["figures", "customers"])
    assert decision.areas == ["figures"]
