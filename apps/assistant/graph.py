"""The Ask Kora graph (ASK-ARCH §3).

    ingest → guard → route → select_tools → agent ─┬─ server tool → tools → agent
                                                   ├─ propose_plan → review_plan
                                                   ├─ frontend tool → compact → end
                                                   └─ answer → check → compact

- **ingest** reads the page context the client published and resolves it
  into facts, re-checking access (``context/``, ASK-CTX-20).
- **guard** is a stub until the injection and policy checks (AK12).
- **route** asks the fast model what kind of question this is, so the agent
  binds tools only when the question needs them (ASK-ARCH-20).
- **select_tools** picks the user's permitted tools that fit the question
  (ASK-TOOL-10, 11).
- **agent** answers with the main model and the selected tools, for at most
  ``MAX_TOOL_ROUNDS`` rounds of lookups per answer. The demo tools are added
  when ``ASSISTANT_DEMO_TOOLS`` is on.
- **tools** runs a round of tool calls (``tools/runner.py``).
- **check** regenerates an answer once when it has a figure no tool result
  supports, then flags it (ASK-ARCH-25).
- **compact** summarises older turns once the history the model sees grows
  past ``ASSISTANT_COMPACT_AFTER_TOKENS``. The checkpoint keeps every message.

Every node is async and uses ``ainvoke`` (ASK-DEC-05).
"""

import json
import operator
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Annotated, Any, Literal, TypedDict

from ag_ui_langgraph import CustomEventNames
from django.conf import settings
from langchain_core.callbacks.manager import adispatch_custom_event
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolCall,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import interrupt
from pydantic import BaseModel

from apps.assistant import demo, prompts
from apps.assistant.context import envelope
from apps.assistant.context import note as context_note
from apps.assistant.genui import surfaces
from apps.assistant.genui.operations import CHAT_TARGET, RENDER_TOOL, render_ui_args
from apps.assistant.llm import ModelTier
from apps.assistant.run_context import NOTICE_EVENT, RunContext, current_run
from apps.assistant.tools import grounding, registry, retrieval, runner
from apps.assistant.tools.access import access_note
from apps.assistant.tools.registry import Permitted

PAGE_CONTEXT_DESCRIPTION = "kora.page_context"
# The client's page context is cut to this many characters.
PAGE_CONTEXT_LIMIT = 4000
# Compacting keeps at least this many of the latest messages word for word.
KEEP_RECENT_MESSAGES = 10

# Config for internal model calls (routing, summaries): the AG-UI adapter
# streams every model call to the client unless its metadata says not to.
QUIET: RunnableConfig = {"metadata": {"emit-messages": False, "emit-tool-calls": False}}

# Rounds of tool calls the model may make for one answer (ASK-ARCH-22).
MAX_TOOL_ROUNDS = 8

RouteKind = Literal["smalltalk", "howto", "data", "action", "live"]
NEEDS_TOOLS: set[str] = {"data", "action", "live"}


def merge_dicts(old: dict, new: dict) -> dict:
    return {**(old or {}), **(new or {})}


# The AG-UI adapter writes the run's frontend tools to state["copilotkit"]
# ["actions"] and its context entries to state["ag-ui"]["context"]. The hyphen
# rules out class syntax.
AskKoraState = TypedDict(
    "AskKoraState",
    {
        "messages": Annotated[list[AnyMessage], add_messages],
        "copilotkit": dict[str, Any],
        "ag-ui": dict[str, Any],
        "page_context": str,
        # The page context each user message was sent with, by message id:
        # a label for the "Now looking at" line and the ids (ASK-CTX-41).
        "contexts": Annotated[dict[str, dict[str, Any]], merge_dicts],
        "route": str,
        # The tools offered for the current question, by name.
        "tools": list[str],
        # Surfaces shown in this thread, each with the tool call whose result
        # it follows, to rebuild history (ASK-AGUI-42).
        "surfaces": Annotated[list[dict[str, Any]], operator.add],
        # Older turns, summarised, and how many messages the summary covers.
        "summary": str,
        "summary_upto": int,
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


class RouteDecision(BaseModel):
    """What the latest user message needs."""

    kind: RouteKind


ModelFactory = Callable[[ModelTier], Any]
Router = Callable[[list[AnyMessage]], Awaitable[str]]
Summariser = Callable[[str, list[AnyMessage]], Awaitable[str]]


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


def demo_tools() -> dict[str, Any]:
    """The development demo tools, when ``ASSISTANT_DEMO_TOOLS`` is on."""

    return demo.DEMO_TOOLS if settings.ASSISTANT_DEMO_TOOLS else {}


def offered_tools(state: AskKoraState, run: RunContext | None) -> dict[str, Permitted]:
    """The selected tools this user may still use. Permission is checked
    again here, not trusted from the selection in state."""

    if run is None:
        return {}
    allowed = registry.permitted(run.principal)
    return {name: allowed[name] for name in state.get("tools", []) if name in allowed}


def current_turn(messages: list[AnyMessage]) -> list[AnyMessage]:
    """The messages since the user's latest message."""

    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], HumanMessage):
            return messages[index + 1 :]
    return list(messages)


def latest_question(messages: list[AnyMessage]) -> str:
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return str(message.content)
    return ""


def tool_rounds(messages: list[AnyMessage]) -> int:
    """How many rounds of tool calls the model made for this answer."""

    return sum(
        1
        for message in current_turn(messages)
        if isinstance(message, AIMessage) and message.tool_calls
    )


def frontend_tools(state: AskKoraState) -> list[dict[str, Any]]:
    """The run's client-side tools in the OpenAI function format."""

    tools = []
    for action in state.get("copilotkit", {}).get("actions", []) or []:
        if not isinstance(action, dict) or action.get("name") in demo.DEMO_TOOLS:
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


def surface_activity(operations: list[dict[str, Any]]) -> dict[str, Any]:
    """The activity message a client keeps for a surface, as the runtime
    builds it from a ``render_ui`` call (``genui:<surfaceId>``)."""

    created = operations[0]["createSurface"]
    surface_id = created["surfaceId"]
    return {
        "id": f"genui:{surface_id}",
        "role": "activity",
        "activityType": "generative-ui-surface",
        "content": {
            "surfaceId": surface_id,
            "target": CHAT_TARGET,
            "catalogId": created["catalogId"],
            "operations": operations,
            "status": "ready",
            "rejected": [],
        },
    }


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


def estimate_tokens(messages: list[AnyMessage]) -> int:
    """A rough count (four characters a token), enough to decide when to
    compact."""

    return sum(len(str(message.content)) for message in messages) // 4


def compact_cut(messages: list[AnyMessage]) -> int:
    """Where to cut old from recent: at a user message, so no tool call is
    split from its result, keeping at least ``KEEP_RECENT_MESSAGES``."""

    for index in range(len(messages) - KEEP_RECENT_MESSAGES, 0, -1):
        if isinstance(messages[index], HumanMessage):
            return index
    return 0


def _record_model(model: Any) -> None:
    run = current_run()
    name = getattr(model, "model_name", None) or getattr(model, "model", None)
    if run is not None and isinstance(name, str):
        run.models_used.add(name)


def noting_failures(
    node: Callable[..., Awaitable[Any]],
) -> Callable[..., Awaitable[Any]]:
    """Keep a node's exception on the run before the adapter swallows it."""

    @wraps(node)
    async def wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            return await node(*args, **kwargs)
        except Exception as error:
            run = current_run()
            if run is not None:
                run.failure = error
            raise

    return wrapped


def build_graph(
    model_factory: ModelFactory,
    checkpointer: Any = None,
    *,
    router: Router | None = None,
    summariser: Summariser | None = None,
):
    """Compile the graph. ``model_factory(tier)`` returns a LangChain chat
    model; ``router`` and ``summariser`` default to the fast model."""

    async def default_router(messages: list[AnyMessage]) -> str:
        model = model_factory(ModelTier.FAST)
        _record_model(model)
        decision = await model.with_structured_output(RouteDecision).ainvoke(
            [
                SystemMessage(
                    content=(
                        "Classify the user's latest message for a contact-centre "
                        "console assistant: smalltalk, howto (how to use the "
                        "product), data (figures or records), action (change "
                        "something) or live (what is happening right now)."
                    )
                ),
                *messages[-6:],
            ],
            QUIET,
        )
        return decision.kind  # type: ignore[union-attr]

    async def default_summariser(previous: str, messages: list[AnyMessage]) -> str:
        model = model_factory(ModelTier.FAST)
        _record_model(model)
        transcript = "\n".join(
            f"{message.type}: {message.content}"
            for message in messages
            if message.content
        )
        reply = await model.ainvoke(
            [
                SystemMessage(
                    content=(
                        "Summarise this conversation between a user and Ask Kora "
                        "in under 200 words. Keep names of records, figures and "
                        "decisions; drop small talk."
                    )
                ),
                HumanMessage(
                    content=f"Earlier summary:\n{previous}\n\nNew turns:\n{transcript}"
                ),
            ],
            QUIET,
        )
        return str(reply.content)

    route_question = router or default_router
    summarise = summariser or default_summariser

    @noting_failures
    async def ingest(state: AskKoraState):
        raw = page_context(state)
        run = current_run()
        if run is None:
            # No user to check access for (graph tests): pass the text on.
            return {"page_context": (raw or "")[:PAGE_CONTEXT_LIMIT]}
        resolved = await context_note.resolve(
            envelope.parse(raw), run.principal, run.timezone
        )
        messages = state.get("messages") or []
        latest = messages[-1] if messages else None
        if not isinstance(latest, HumanMessage) or not latest.id:
            return {"page_context": resolved.note[:PAGE_CONTEXT_LIMIT]}
        earlier = list((state.get("contexts") or {}).values())
        previous = earlier[-1]["label"] if earlier else None
        moved = context_note.changed_line(previous, resolved.label)
        note = "\n".join(part for part in (resolved.note, moved) if part)
        return {
            "page_context": note[:PAGE_CONTEXT_LIMIT],
            "contexts": {
                latest.id: {"label": resolved.label, "context": resolved.stored}
            },
        }

    @noting_failures
    async def guard(state: AskKoraState):
        # Injection and policy checks arrive in AK12 (ASK-QA-01).
        return {}

    @noting_failures
    async def route(state: AskKoraState):
        messages = state.get("messages") or []
        if not messages or not isinstance(messages[-1], HumanMessage):
            return {}
        try:
            kind = await route_question(model_messages(messages))
        except Exception:
            # Routing is an optimisation; answer with tools rather than fail.
            kind = "data"
        return {"route": kind}

    @noting_failures
    async def select_tools(state: AskKoraState):
        run = current_run()
        messages = state.get("messages") or []
        needs_tools = state.get("route", "data") in NEEDS_TOOLS
        if run is None or run.degraded or not needs_tools:
            return {"tools": []}
        allowed = registry.permitted(run.principal)
        chosen = await retrieval.select(
            latest_question(messages), [item.spec for item in allowed.values()]
        )
        return {"tools": [spec.name for spec in chosen]}

    def system_prompt(
        state: AskKoraState, *, offered: bool, demo_bound: bool, capped: bool
    ):
        run = current_run()
        degraded = bool(run and run.degraded)
        needs_tools = state.get("route", "data") in NEEDS_TOOLS
        if offered:
            tools_mode = "data"
        else:
            tools_mode = "none" if needs_tools else ""
        access = ""
        if run is not None and needs_tools and not degraded:
            access = access_note(registry.permitted(run.principal))
        return prompts.compose(
            role=run.principal.role if run else None,
            organisation_name=run.organisation_name if run else "",
            timezone=run.timezone if run else "UTC",
            page_context=state.get("page_context") or None,
            tools=tools_mode,
            demo=demo_bound,
            access=access,
            capped=capped,
            degraded=degraded,
            summary=state.get("summary", ""),
        )

    def visible_history(state: AskKoraState) -> list[AnyMessage]:
        history = model_messages(state.get("messages", []))
        if state.get("summary"):
            history = history[state.get("summary_upto", 0) :]
        return history

    @noting_failures
    async def agent(state: AskKoraState, config: RunnableConfig):
        run = current_run()
        degraded = bool(run and run.degraded)
        needs_tools = state.get("route", "data") in NEEDS_TOOLS
        capped = tool_rounds(state.get("messages", [])) >= MAX_TOOL_ROUNDS
        usable = needs_tools and not degraded and not capped
        offered = offered_tools(state, run) if usable else {}
        demo_bound = demo_tools() if usable else {}
        prompt = system_prompt(
            state, offered=bool(offered), demo_bound=bool(demo_bound), capped=capped
        )
        if run is not None:
            run.prompt_hash = prompt.hash
        model = model_factory(ModelTier.MAIN)
        _record_model(model)
        tools = [
            *(item.spec.model_schema() for item in offered.values()),
            *demo_bound.values(),
            *frontend_tools(state),
        ]
        if tools:
            model = model.bind_tools(tools)
        response = await model.ainvoke(
            [SystemMessage(content=prompt.text), *visible_history(state)], config
        )
        return {"messages": [response]}

    @noting_failures
    async def run_tools(state: AskKoraState, config: RunnableConfig):
        run = current_run()
        calls = last_tool_calls(state)
        offered = offered_tools(state, run)
        ran: dict[str, ToolMessage] = {}
        registry_calls = [call for call in calls if call["name"] in offered]
        if registry_calls and run is not None:
            for message in await runner.run_calls(registry_calls, offered, run, config):
                ran[message.tool_call_id] = message
        results: list[ToolMessage] = []
        shown: list[dict[str, Any]] = []
        for call in calls:
            if call["id"] in ran:
                results.append(ran[call["id"]])
                continue
            if call["name"] == demo.get_kpi_snapshot.name and demo_tools():
                data = json.loads(await demo.get_kpi_snapshot.ainvoke(call["args"]))
                operations = surfaces.kpi_overview(**demo.overview_parts(data))
                await emit_surface(operations, config)
                shown.append(
                    {
                        "after_tool_call": call["id"],
                        "message": surface_activity(operations),
                    }
                )
                content = json.dumps(
                    {"shown_to_user": "cards, chart and table", "data": data}
                )
            elif call["name"] in demo_tools():
                content = f"Tool {call['name']} was not run: call one tool at a time."
            else:
                content = (
                    f"Tool {call['name']} was not run: there is no such tool for "
                    "this user."
                )
            results.append(ToolMessage(content=content, tool_call_id=call["id"]))
        return {"messages": results, "surfaces": shown}

    @noting_failures
    async def check(state: AskKoraState, config: RunnableConfig):
        """Regenerate an answer whose figures no tool result supports, once;
        if the new one still has such figures, keep it and flag it."""

        messages = state.get("messages") or []
        answer = messages[-1] if messages else None
        if not isinstance(answer, AIMessage) or answer.tool_calls:
            return {}
        results = [
            str(message.content)
            for message in current_turn(messages)
            if isinstance(message, ToolMessage)
        ]
        if not results:
            return {}  # nothing was looked up, so nothing to check against
        known_text = latest_question(messages) + "\n" + state.get("page_context", "")
        missing = grounding.ungrounded(str(answer.content), results, known_text)
        if not missing:
            return {}
        prompt = system_prompt(state, offered=True, demo_bound=False, capped=False)
        model = model_factory(ModelTier.MAIN)
        _record_model(model)
        correction = SystemMessage(
            content=(
                "Your last answer had figures that are not in any tool result: "
                f"{', '.join(missing)}. Rewrite the answer using only figures "
                "from the tool results. If a figure isn't there, say you don't "
                "have it."
            )
        )
        history = visible_history(state)[:-1]
        reply = await model.ainvoke(
            [SystemMessage(content=prompt.text), *history, correction], QUIET
        )
        # Same id: the client replaces the streamed draft with this answer.
        fixed = AIMessage(content=reply.content, id=answer.id)
        if grounding.ungrounded(str(fixed.content), results, known_text):
            run = current_run()
            if run is not None:
                run.ungrounded = True
            await adispatch_custom_event(
                NOTICE_EVENT,
                {
                    "kind": "unverified",
                    "message": "Some figures in this answer couldn't be matched "
                    "to Kora's data. Check them in Reports before you use them.",
                },
                config=config,
            )
        return {"messages": [fixed]}

    @noting_failures
    async def review_plan(state: AskKoraState):
        calls = last_tool_calls(state)
        call = next(call for call in calls if call["name"] == demo.propose_plan.name)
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

    @noting_failures
    async def compact(state: AskKoraState):
        history = model_messages(state.get("messages", []))
        start = state.get("summary_upto", 0) if state.get("summary") else 0
        if estimate_tokens(history[start:]) <= settings.ASSISTANT_COMPACT_AFTER_TOKENS:
            return {}
        cut = compact_cut(history)
        if cut <= start:
            return {}
        summary = await summarise(state.get("summary", ""), history[start:cut])
        return {"summary": summary, "summary_upto": cut}

    def after_agent(state: AskKoraState) -> str:
        names = {call["name"] for call in last_tool_calls(state)}
        if demo.propose_plan.name in names and demo_tools():
            return "review_plan"
        frontend = {tool["function"]["name"] for tool in frontend_tools(state)}
        if names - frontend:
            # Server tools, or a name no tool has: the tools node answers it.
            return "tools"
        if names:
            return "compact"  # a frontend tool, which the client runs
        return "check"

    builder = StateGraph(AskKoraState, output_schema=PublicState)
    builder.add_node("ingest", ingest)
    builder.add_node("guard", guard)
    builder.add_node("route", route)
    builder.add_node("select_tools", select_tools)
    builder.add_node("agent", agent)
    builder.add_node("tools", run_tools)
    builder.add_node("review_plan", review_plan)
    builder.add_node("check", check)
    builder.add_node("compact", compact)
    builder.add_edge(START, "ingest")
    builder.add_edge("ingest", "guard")
    builder.add_edge("guard", "route")
    builder.add_edge("route", "select_tools")
    builder.add_edge("select_tools", "agent")
    builder.add_conditional_edges(
        "agent", after_agent, ["tools", "review_plan", "check", "compact"]
    )
    builder.add_edge("tools", "agent")
    builder.add_edge("review_plan", "agent")
    builder.add_edge("check", "compact")
    builder.add_edge("compact", END)
    return builder.compile(checkpointer=checkpointer)
