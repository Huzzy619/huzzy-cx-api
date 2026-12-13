"""The hello graph through the real AG-UI adapter, with a scripted model."""

import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from apps.assistant.agent import make_agent
from apps.assistant.graph import PAGE_CONTEXT_DESCRIPTION, build_graph, model_messages
from apps.assistant.tests.fakes import (
    ScriptedModel,
    collect,
    render_ui_operations,
    run_input,
    tool_call,
)

pytestmark = pytest.mark.unit


def _agent(*replies):
    model = ScriptedModel(responses=list(replies), calls=[])
    graph = build_graph(lambda: model, checkpointer=InMemorySaver())
    return make_agent(graph), model


def _types(events):
    return [event.type for event in events]


async def test_plain_answer_streams_text_between_run_events():
    agent, _ = _agent(AIMessage(content="Hello from Kora."))

    events = await collect(agent.clone(), run_input("hi"))

    types = _types(events)
    assert types[0] == "RUN_STARTED"
    assert types[-1] == "RUN_FINISHED"
    text = "".join(e.delta for e in events if e.type == "TEXT_MESSAGE_CONTENT")
    assert text == "Hello from Kora."


async def test_data_tool_emits_a_server_built_render_ui_surface():
    agent, model = _agent(
        tool_call("get_kpi_snapshot", {"period": "today"}),
        AIMessage(content="Here are today's figures."),
    )

    events = await collect(agent.clone(), run_input("how are we doing today?"))

    (operation,) = render_ui_operations(events)
    assert operation["version"] == "1.0"
    assert (
        operation["createSurface"]["catalogId"] == "https://kora.cx/a2ui/assistant/v1"
    )
    # The model saw the data tool's result before its final answer.
    assert any(
        getattr(message, "type", "") == "tool" and "shown_to_user" in message.content
        for message in model.calls[-1]
    )
    assert _types(events)[-1] == "RUN_FINISHED"


async def test_page_context_reaches_the_prompt_fenced_as_data():
    agent, model = _agent(AIMessage(content="You are on Reports."))
    context = [
        {
            "description": PAGE_CONTEXT_DESCRIPTION,
            "value": json.dumps({"route": "/app/reports"}),
        }
    ]

    await collect(agent.clone(), run_input("where am I?", context=context))

    system = model.calls[0][0].content
    assert "<page_context>" in system
    assert '"/app/reports"' in system


async def test_frontend_tool_is_bound_and_ends_the_run_for_the_client():
    open_record = {
        "name": "open_record",
        "description": "Open a record in the console.",
        "parameters": {
            "type": "object",
            "properties": {"type": {"type": "string"}, "id": {"type": "string"}},
            "required": ["type", "id"],
        },
    }
    agent, model = _agent(
        tool_call("open_record", {"type": "interaction", "id": "int_1"}),
        AIMessage(content="never reached"),
    )

    events = await collect(agent.clone(), run_input("open it", tools=[open_record]))

    bound = {
        getattr(tool, "name", None) or tool["function"]["name"]
        for tool in model.bound_tools
    }
    assert {"get_kpi_snapshot", "propose_plan", "open_record"} <= bound
    starts = [e for e in events if e.type == "TOOL_CALL_START"]
    assert [e.tool_call_name for e in starts] == ["open_record"]
    # The graph stopped after the call: the client runs the tool.
    assert len(model.calls) == 1


async def test_plan_interrupts_and_resumes_with_the_decision():
    agent, model = _agent(
        tool_call("propose_plan", {"title": "Pause campaign", "steps": ["Pause it"]}),
        AIMessage(content="The plan was approved."),
    )

    first = await collect(
        agent.clone(), run_input("pause the campaign", thread_id="t-plan")
    )

    interrupts = [e for e in first if e.type == "CUSTOM" and e.name == "on_interrupt"]
    assert interrupts, _types(first)
    payload = interrupts[0].value
    payload = json.loads(payload) if isinstance(payload, str) else payload
    assert payload["kind"] == "plan"
    assert payload["steps"] == ["Pause it"]

    resumed = await collect(
        agent.clone(),
        run_input(
            "",
            thread_id="t-plan",
            forwarded_props={"command": {"resume": {"decision": "approve"}}},
        ),
    )

    text = "".join(e.delta for e in resumed if e.type == "TEXT_MESSAGE_CONTENT")
    assert text == "The plan was approved."
    assert "approved" in model.calls[-1][-1].content


async def test_state_snapshots_expose_no_raw_messages_or_internal_keys():
    agent, _ = _agent(
        tool_call("get_kpi_snapshot", {"period": "today"}),
        AIMessage(content="Done."),
    )

    events = await collect(agent.clone(), run_input("figures please"))

    snapshots = [e.snapshot for e in events if e.type == "STATE_SNAPSHOT"]
    assert snapshots
    for snapshot in snapshots:
        assert set(snapshot) <= {"tools", "ui"}, set(snapshot)


async def test_every_tool_call_of_a_plan_message_gets_an_answer():
    two_plans = AIMessage(
        content="",
        tool_calls=[
            {
                "id": "plan_a",
                "name": "propose_plan",
                "args": {"title": "A", "steps": ["a"]},
            },
            {
                "id": "plan_b",
                "name": "propose_plan",
                "args": {"title": "B", "steps": ["b"]},
            },
        ],
    )
    agent, model = _agent(two_plans, AIMessage(content="Rejected."))

    await collect(agent.clone(), run_input("do two things", thread_id="t-two"))
    await collect(
        agent.clone(),
        run_input(
            "",
            thread_id="t-two",
            forwarded_props={"command": {"resume": {"decision": "reject"}}},
        ),
    )

    answered = {
        message.tool_call_id
        for message in model.calls[-1]
        if getattr(message, "type", "") == "tool"
    }
    assert answered == {"plan_a", "plan_b"}


def test_model_never_sees_the_clients_answer_to_an_emitted_surface():
    """The client answers the emitted render_ui call, which is not in state."""

    asked = tool_call("get_kpi_snapshot")
    answered = ToolMessage(content="{}", tool_call_id=asked.tool_calls[0]["id"])
    surface_ack = ToolMessage(content='{"status":"rendered"}', tool_call_id="render-1")
    thread = [
        HumanMessage(content="KPIs"),
        asked,
        answered,
        AIMessage(content="Here they are."),
        surface_ack,
        HumanMessage(content="Now plan it"),
    ]

    assert surface_ack not in model_messages(thread)
    assert answered in model_messages(thread)
    assert len(model_messages(thread)) == len(thread) - 1
