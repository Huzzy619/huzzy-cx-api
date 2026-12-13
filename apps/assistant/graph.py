"""The AK00 hello graph: one model node, one demo data tool, one plan interrupt.

It proves the wiring that AK01 builds on, not Ask Kora's real behaviour:

- page context from the client (``useAgentContext``) reaches the prompt;
- frontend tools (``useFrontendTool``) are bound to the model and run in the
  browser or the app, so the graph ends when the model calls one;
- a server tool returns data, and the graph emits a server-built A2UI surface
  as a ``render_ui`` tool call, which the CopilotKit runtime validates and
  turns into a surface on web and mobile;
- ``propose_plan`` pauses the run with ``interrupt()``; ``useInterrupt`` shows
  the plan card and ``resolve()`` resumes it.

The data tool returns fixed demo numbers. Real tools arrive in AK02.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, TypedDict

from ag_ui_langgraph import CustomEventNames
from langchain_core.callbacks.manager import adispatch_custom_event
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    SystemMessage,
    ToolCall,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import interrupt

from apps.assistant.genui import surfaces
from apps.assistant.genui.operations import RENDER_TOOL, render_ui_args

PAGE_CONTEXT_DESCRIPTION = "kora.page_context"

# The AG-UI adapter writes the run's frontend tools to state["copilotkit"]
# ["actions"] and its context entries to state["ag-ui"]["context"]. The hyphen
# rules out class syntax.
AskKoraState = TypedDict(
    "AskKoraState",
    {
        "messages": Annotated[list[AnyMessage], add_messages],
        "copilotkit": dict[str, Any],
        "ag-ui": dict[str, Any],
    },
    total=False,
)


class PublicState(TypedDict, total=False):
    """The only state the client sees in AG-UI ``STATE_SNAPSHOT`` events.

    The adapter filters snapshots to the graph's output keys. Without this, a
    snapshot carries every raw message (model metadata, token usage, full
    tool results) and the adapter's internal keys. Empty for now; shared UI
    state goes here when a sprint needs it.
    """

    ui: dict[str, Any]


SYSTEM_PROMPT = (Path(__file__).parent / "prompts" / "hello.md").read_text().strip()


@tool
def get_kpi_snapshot(period: str = "today") -> str:
    """Show headline contact-centre figures.

    ``period`` is today, yesterday or last_7_days.
    """

    return json.dumps(_demo_kpis(period))


@tool
def propose_plan(title: str, steps: list[str]) -> str:
    """Propose a plan of changes for the user to approve before anything runs."""

    # Never runs: the review_plan node handles this call with an interrupt.
    raise NotImplementedError


SERVER_TOOLS = {tool_.name: tool_ for tool_ in (get_kpi_snapshot, propose_plan)}


ANSWERED_PER_HOUR = [92, 188, 241, 230, 207, 126]


def _demo_kpis(period: str) -> dict[str, Any]:
    hours = ["08:00", "10:00", "12:00", "14:00", "16:00", "18:00"]
    return {
        "period": period,
        "metrics": [
            {
                "label": "Answered calls",
                "value": "1,284",
                "delta": "+4.1%",
                "trend": "up",
                "caption": "Demo data",
            },
            {
                "label": "Service level",
                "value": "87%",
                "delta": "-2 pts",
                "trend": "down",
                "caption": "Demo data",
            },
        ],
        "chart": {
            "title": "Calls per hour",
            "series": [
                {
                    "name": "Answered",
                    "points": [
                        {"x": hour, "y": y}
                        for hour, y in zip(hours, ANSWERED_PER_HOUR, strict=True)
                    ],
                }
            ],
        },
        "table": {
            "title": "Busiest queues",
            "columns": [
                {"key": "queue", "label": "Queue"},
                {"key": "waiting", "label": "Waiting", "align": "end"},
                {"key": "sla", "label": "Service level", "align": "end"},
            ],
            "rows": [
                {"queue": "Billing", "waiting": 7, "sla": "81%"},
                {"queue": "Support", "waiting": 4, "sla": "90%"},
                {"queue": "Sales", "waiting": 1, "sla": "97%"},
            ],
        },
    }


def _overview_parts(data: dict[str, Any]) -> dict[str, Any]:
    return {key: data[key] for key in ("metrics", "chart", "table")}


def page_context(state: AskKoraState) -> str | None:
    """The page-context entry the client published, as JSON text."""

    for entry in state.get("ag-ui", {}).get("context", []) or []:
        # The adapter passes AG-UI ``Context`` models; a resumed state has dicts.
        if isinstance(entry, dict):
            description, value = entry.get("description"), entry.get("value")
        else:
            description = getattr(entry, "description", None)
            value = getattr(entry, "value", None)
        if description == PAGE_CONTEXT_DESCRIPTION:
            return value if isinstance(value, str) else json.dumps(value)
    return None


def frontend_tools(state: AskKoraState) -> list[dict[str, Any]]:
    """The run's client-side tools in the OpenAI function format."""

    tools = []
    for action in state.get("copilotkit", {}).get("actions", []) or []:
        if not isinstance(action, dict) or action.get("name") in SERVER_TOOLS:
            continue
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": action["name"],
                    "description": action.get("description", ""),
                    "parameters": action.get("parameters") or {"type": "object"},
                },
            }
        )
    return tools


async def emit_surface(
    operations: list[dict[str, Any]], config: RunnableConfig
) -> None:
    """Send a server-built surface to the client as a ``render_ui`` call."""

    await adispatch_custom_event(
        CustomEventNames.ManuallyEmitToolCall.value,
        {
            "name": RENDER_TOOL,
            "args": render_ui_args(operations),
            "id": f"surface-{operations[0]['createSurface']['surfaceId']}",
        },
        config=config,
    )


def last_tool_calls(state: AskKoraState) -> list[ToolCall]:
    """The tool calls of the last message, when the model made it."""

    messages = state.get("messages") or []
    last = messages[-1] if messages else None
    return last.tool_calls if isinstance(last, AIMessage) else []


def model_messages(messages: list[AnyMessage]) -> list[AnyMessage]:
    """The thread as the model may see it, without orphan tool results.

    The client answers the ``render_ui`` call that the graph emits for a
    server-built surface (``{"status": "rendered", ...}``). That call is not
    in the graph's state, so its result answers nothing, and the model
    provider rejects a tool message without a matching tool call.
    """

    called: set[str] = set()
    kept: list[AnyMessage] = []
    for message in messages:
        if isinstance(message, AIMessage):
            called.update(call["id"] or "" for call in message.tool_calls)
        if isinstance(message, ToolMessage) and message.tool_call_id not in called:
            continue
        kept.append(message)
    return kept


def build_graph(model_factory: Callable[[], Any], checkpointer: Any = None):
    """Compile the hello graph. ``model_factory`` returns a LangChain chat model."""

    async def agent(state: AskKoraState, config: RunnableConfig):
        prompt = SYSTEM_PROMPT
        context = page_context(state)
        if context:
            prompt += f"\n\n<page_context>\n{context}\n</page_context>"
        tools = [*SERVER_TOOLS.values(), *frontend_tools(state)]
        model = model_factory().bind_tools(tools)
        response = await model.ainvoke(
            [SystemMessage(content=prompt), *model_messages(state.get("messages", []))],
            config,
        )
        return {"messages": [response]}

    async def run_tools(state: AskKoraState, config: RunnableConfig):
        results = []
        for call in last_tool_calls(state):
            if call["name"] == get_kpi_snapshot.name:
                data = json.loads(await get_kpi_snapshot.ainvoke(call["args"]))
                await emit_surface(
                    surfaces.kpi_overview(**_overview_parts(data)),
                    config,
                )
                content = json.dumps(
                    {"shown_to_user": "cards, chart and table", "data": data}
                )
            else:
                content = f"Tool {call['name']} was not run: call one tool at a time."
            results.append(ToolMessage(content=content, tool_call_id=call["id"]))
        return {"messages": results}

    async def review_plan(state: AskKoraState):
        calls = last_tool_calls(state)
        call = next(call for call in calls if call["name"] == propose_plan.name)
        decision = interrupt(
            {
                "kind": "plan",
                "plan_id": call["id"],
                "revision": 1,
                "title": call["args"].get("title", ""),
                "steps": call["args"].get("steps", []),
            }
        )
        approved = isinstance(decision, dict) and decision.get("decision") == "approve"
        content = (
            "The user approved the plan. This build does not run plans: say so."
            if approved
            else "The user rejected the plan. Nothing was changed."
        )
        # Every call of the message needs an answer, or the next model call
        # fails. Models do send several plans at once despite the prompt.
        results = [ToolMessage(content=content, tool_call_id=call["id"])]
        results += [
            ToolMessage(
                content="Not run: propose one plan with all the steps.",
                tool_call_id=other["id"],
            )
            for other in calls
            if other["id"] != call["id"]
        ]
        return {"messages": results}

    def after_agent(state: AskKoraState) -> str:
        names = {call["name"] for call in last_tool_calls(state)}
        if propose_plan.name in names:
            return "review_plan"
        if names & SERVER_TOOLS.keys():
            return "tools"
        # No tool, or a frontend tool that the client runs: the run ends here.
        return END

    builder = StateGraph(AskKoraState, output_schema=PublicState)
    builder.add_node("agent", agent)
    builder.add_node("tools", run_tools)
    builder.add_node("review_plan", review_plan)
    builder.add_edge(START, "agent")
    builder.add_conditional_edges("agent", after_agent, ["tools", "review_plan", END])
    builder.add_edge("tools", "agent")
    builder.add_edge("review_plan", "agent")
    return builder.compile(checkpointer=checkpointer)
