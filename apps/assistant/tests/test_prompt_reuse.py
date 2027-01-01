"""What Ask Kora sends a model only grows within a conversation, so providers
charge the lower price for the part they have already read."""

import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from apps.ai_core import caching
from apps.assistant import notes, prompts
from apps.assistant.agent import make_agent
from apps.assistant.graph import RouteDecision, router_transcript
from apps.assistant.tests.fakes import (
    ScriptedModel,
    collect,
    run_input,
    running_as,
    scripted_graph,
    stub_agent_figures,
    tool_call,
)
from apps.assistant.tools import areas, registry
from apps.assistant.tools.domains.workflow_builder import WorkflowStep
from apps.assistant.tools.spec import ToolKind

pytestmark = pytest.mark.unit

NAVIGATE = {
    "name": "navigate",
    "description": "Go to a page.",
    "parameters": {"type": "object", "properties": {"page": {"type": "string"}}},
}


class Claude:
    _llm_type = "anthropic-chat"


class RecordingModel(ScriptedModel):
    """Also keeps the tools offered with each call."""

    offered: list[list[str]] = []

    def _generate(self, messages, *args, **kwargs):
        self.offered.append([tool["function"]["name"] for tool in self.bound_tools])
        return super()._generate(messages, *args, **kwargs)


def _agent(decisions, *replies):
    left = list(decisions)

    async def router(messages):  # noqa: ARG001
        return left.pop(0)

    model = RecordingModel(responses=list(replies), calls=[], offered=[])

    return make_agent(scripted_graph(model, router=router)), model


def _same_start(shorter, longer):
    return [m.content for m in longer[: len(shorter)]] == [m.content for m in shorter]


async def test_a_conversation_keeps_its_tools_and_only_grows(monkeypatch):
    stub_agent_figures(monkeypatch)
    figures = RouteDecision(kind="data", areas=["figures"])
    agent, model = _agent(
        [figures, RouteDecision(kind="smalltalk"), figures],
        tool_call("analytics_by_agent", {"period": "last_30_days"}),
        AIMessage(content="Here they are."),
        AIMessage(content="You're welcome."),
        AIMessage(content="Still the same."),
    )

    with running_as("owner"):
        for text in ("figures please", "thanks", "and escalations?"):
            await collect(agent.clone(), run_input(text))

    assert len(model.calls) == 4
    assert model.offered[0] and all(o == model.offered[0] for o in model.offered)

    for shorter, longer in zip(model.calls, model.calls[1:], strict=False):
        assert _same_start(shorter, longer)


async def test_asking_only_to_open_a_page_takes_one_answer_from_the_model():
    agent, model = _agent(
        [RouteDecision(kind="open", areas=["account"])],
        tool_call("navigate", {"page": "billing"}),
        AIMessage(content="never reached"),
    )

    with running_as("owner"):
        await collect(agent.clone(), run_input("open billing", tools=[NAVIGATE]))
        config = {"configurable": {"thread_id": "thread-1"}}
        state = await agent.graph.aget_state(config)
        asked = state.values["messages"][-1]
        done = ToolMessage(
            content="Opened Billing.", tool_call_id=asked.tool_calls[0]["id"]
        )
        await agent.graph.ainvoke({"messages": [done]}, config)
        state = await agent.graph.aget_state(config)

    assert state.values["messages"][-1].content == "Opened Billing."
    assert len(model.calls) == 1


def test_a_note_says_only_what_changed():
    first = [HumanMessage(content="hi", id="u1")]
    state = {"messages": first}
    state |= notes.write(state, page="Page: Reports", screen="buttons", timezone="UTC")
    assert "Page: Reports" in state["notes"]["u1"]
    assert "buttons" in state["notes"]["u1"]

    state["messages"] = [*first, HumanMessage(content="and now?", id="u2")]
    same = notes.write(state, page="Page: Reports", screen="buttons", timezone="UTC")
    assert "Reports" not in same["notes"]["u2"] and "<now>" in same["notes"]["u2"]

    gone = notes.write(state, page="", screen="buttons", timezone="UTC")
    assert "Not shared." in gone["notes"]["u2"]


def test_a_note_never_goes_on_a_result_the_model_does_not_read():
    messages = [
        HumanMessage(content="hi", id="u1"),
        ToolMessage(content="rendered", tool_call_id="render-1"),
    ]
    assert notes.write({"messages": messages}, page="Page: X", screen="") == {}


def test_claude_is_told_what_to_store_and_other_models_get_plain_text():
    prompt = prompts.compose(role="admin", tools="data")
    marked = caching.system_message(Claude(), prompt.shared, prompt.personal)
    assert [("cache_control" in block) for block in marked.content] == [True, False]
    plain = caching.system_message(object(), prompt.shared, prompt.personal)
    assert plain == SystemMessage(content=prompt.text)

    tools = [spec.model_schema() for spec in list(registry.all_tools())[:2]]
    first, last = caching.shared_tools(Claude(), tools)
    assert first == tools[0] and last["cache_control"] == {"type": "ephemeral"}
    assert last["name"] == tools[1]["function"]["name"]
    assert caching.shared_tools(object(), tools) == tools
    assert caching.conversation_cache(object()) == {}


def test_the_shared_part_of_the_prompt_is_the_same_for_everyone():
    owner = prompts.compose(role="owner", organisation_name="Ada Ltd", tools="data")
    agent = prompts.compose(role="agent", organisation_name="Obi Ltd", tools="data")
    assert owner.shared == agent.shared and owner.personal != agent.personal


def test_every_tool_belongs_to_an_area_or_is_always_offered():
    for spec in registry.all_tools():
        placed = areas.area_of(spec) or spec.core or spec.domain in areas.ALWAYS
        assert placed or spec.name == "get_current_time", spec.name


def test_changes_are_offered_only_when_asked_for():
    specs = list(registry.all_tools())
    looking = areas.tools_in(["team"], specs, changes=False)
    changing = areas.tools_in(["team"], specs, changes=True)
    assert all(spec.kind != ToolKind.WRITE for spec in looking)
    assert any(spec.kind == ToolKind.WRITE for spec in changing)


def test_areas_add_up_until_there_are_too_many():
    assert areas.widen(["figures"], ["team"]) == ["figures", "team"]
    full = ["figures", "conversations", "team"]
    assert areas.widen(full, ["account"]) == ["account"]


def test_the_router_reads_short_text_without_lookup_results():
    text = router_transcript(
        [
            HumanMessage(content="x" * 5000),
            ToolMessage(content="secret rows", tool_call_id="c1"),
            HumanMessage(content="and now?"),
        ]
    )
    assert "secret rows" not in text and len(text) < 700


def test_a_human_step_takes_the_queue_by_either_name():
    step = {"key": "person", "kind": "human", "label": "A person"}
    one = WorkflowStep(**step, config={"queue_id": "q-1"})
    assert json.loads(one.model_dump_json())["config"] == {"queue": "q-1"}
