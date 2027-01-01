"""The Ask Kora graph (ASK-ARCH §3).

    ingest → guard → route → select_tools → agent ─┬─ server tool → tools → agent
                                                   ├─ write tool → draft_plan → compact
                                                   ├─ frontend tool → compact → end
                                                   └─ answer → check → compact

- **ingest** reads the page context the client published and resolves it
  into facts, re-checking access (``context/``, ASK-CTX-20). They are kept with
  the message they came with (``notes.py``).
- **guard** is a stub until the injection and policy checks (AK12).
- **route** asks the fast model what kind of question this is and which areas
  of the product it is about, so the agent binds tools only when the question
  needs them (ASK-ARCH-20).
- **select_tools** offers the user's permitted tools in those areas, and keeps
  them for the rest of the conversation (``tools/areas.py``, ASK-TOOL-10, 11).
- **agent** answers with the main model and the selected tools, for at most
  ``MAX_TOOL_ROUNDS`` rounds of lookups per answer.
- **draft_plan** turns the model's write tool calls into a plan, previewed by
  code, and pauses for the user to approve or reject it (``plans/``,
  ASK-PLAN-10, 11). Nothing changes until they approve.
- **tools** runs a round of tool calls (``tools/runner.py``). Each result
  lists the surfaces it can be shown as (``genui/select.py``); the model
  picks some with ``show``, and the surface is built from the stored lookup
  (ASK-UI-02). The runtime's own ``render_ui`` tool is never offered to the
  model: answers carry only server-built surfaces.
- **check** regenerates an answer once when it has a figure no tool result
  supports, then flags it (ASK-ARCH-25).
- **compact** summarises older turns once the history the model sees grows
  past ``ASSISTANT_COMPACT_AFTER_TOKENS``. The checkpoint keeps every message.

The model reads tools, instructions and conversation in that order, and each
only grows during a conversation, so the provider can reuse what it has already
read (``apps/ai_core/caching.py``).

Every node is async and uses ``ainvoke`` (ASK-DEC-05).
"""

import logging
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
from pydantic import BaseModel, field_validator

from apps.ai_core import caching
from apps.ai_core.chat import message_text, structured_model
from apps.assistant import memory_chat, notes, prompts, thinking
from apps.assistant.context import envelope
from apps.assistant.context import note as context_note
from apps.assistant.frames import with_frames
from apps.assistant.genui import sanitize, select, surfaces
from apps.assistant.genui.catalog import CatalogError
from apps.assistant.genui.operations import CHAT_TARGET, RENDER_TOOL, render_ui_args
from apps.assistant.llm import ModelTier
from apps.assistant.notes import (
    PAGE_CONTEXT_DESCRIPTION,
    PAGE_CONTEXT_LIMIT,
    SCREEN_DESCRIPTION,
    SCREEN_LIMIT,
)
from apps.assistant.plans import decisions, drafting, events
from apps.assistant.run_context import NOTICE_EVENT, TURN_EVENT, RunContext, current_run
from apps.assistant.services.personal import memory
from apps.assistant.tools import areas, grounding, registry, retrieval, runner
from apps.assistant.tools.access import access_note
from apps.assistant.tools.areas import AreaName
from apps.assistant.tools.registry import Permitted
from apps.assistant.tools.spec import ToolKind
from apps.common.exceptions import KoraError

logger = logging.getLogger(__name__)

# Compacting keeps at least this many of the latest messages word for word.
KEEP_RECENT_MESSAGES = 10

# Config for internal model calls (routing, summaries): the AG-UI adapter
# streams every model call to the client unless its metadata says not to.
QUIET: RunnableConfig = {"metadata": {"emit-messages": False, "emit-tool-calls": False}}

# The result of a clarifying question the user moved on from.
UNANSWERED = "The user didn't answer this and asked something else."

# Rounds of tool calls the model may make for one answer (ASK-ARCH-22).
MAX_TOOL_ROUNDS = 8

RouteKind = Literal["smalltalk", "howto", "open", "data", "action", "live"]
NEEDS_TOOLS: set[str] = {"open", "data", "action", "live"}
BUILDERS = {"agent_builder", "workflow_builder"}
# The app's tools that only open something.
OPENERS = frozenset({"navigate", "open_record"})
# The router reads this many of the latest messages, each cut short: enough to
# tell what the question is about.
ROUTER_MESSAGES = 6
ROUTER_MESSAGE_LIMIT = 600


def merge_dicts(old: dict, new: dict) -> dict:
    return {**(old or {}), **(new or {})}


def merge_provenance(
    old: dict[str, list[dict[str, Any]]], new: dict[str, list[dict[str, Any]]]
) -> dict[str, list[dict[str, Any]]]:
    """Add lookups to each question's list."""

    merged = dict(old or {})
    for question, entries in (new or {}).items():
        merged[question] = [*merged.get(question, []), *entries]

    return merged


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
        # "voice" when the question was spoken: the answer is written to be
        # read aloud.
        "modality": str,
        # The page context each user message was sent with, by message id:
        # a label for the "Now looking at" line and the ids (ASK-CTX-41).
        "contexts": Annotated[dict[str, dict[str, Any]], merge_dicts],
        # The note kept with each message, by message or tool call id, and the
        # page, screen and memories last noted (``notes.py``).
        "notes": Annotated[dict[str, str], merge_dicts],
        "noted": dict[str, str],
        # Which of the model's earlier reasoning can't be sent back to it
        # (``thinking.py``).
        "thinking": dict[str, Any],
        # Tools that suit the page the user is on, by name.
        "page_tools": list[str],
        "route": str,
        # The areas the router named, or None when it couldn't say.
        "route_areas": list[str] | None,
        # The areas offered in this conversation, and whether tools that change
        # something are offered with them.
        "areas": list[str],
        "changes": bool,
        # The tools offered for the current question, by name. Not called
        # "tools": the AG-UI adapter keeps the app's own tools under that
        # name and takes ours for broken tool definitions.
        "offered": list[str],
        # Surfaces shown in this thread, each with the tool call whose result
        # it follows, to rebuild history (ASK-AGUI-42).
        "surfaces": Annotated[list[dict[str, Any]], operator.add],
        # This answer's lookups by tool call id ({tool, args, data}), and the
        # surfaces they can be shown as by candidate id ({call, kind, about,
        # title}). Both start empty with each question.
        "lookups": dict[str, dict[str, Any]],
        "candidates": dict[str, dict[str, Any]],
        # What was looked up for each question, by user message id, for
        # "How I got this" (ASK-UX-30).
        "provenance": Annotated[dict[str, list[dict[str, Any]]], merge_provenance],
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
    # Every area it touches, usually one; none for smalltalk.
    areas: list[AreaName] = []

    @field_validator("areas", mode="before")
    @classmethod
    def known_areas(cls, value: Any) -> Any:
        """A small model sometimes makes up a name; the others still count."""

        return areas.ordered(value) if isinstance(value, list) else value


ROUTER_PROMPT = (
    "Classify the user's latest message for a contact-centre console assistant.\n"
    "kind:\n"
    "- smalltalk\n"
    "- howto: how to use the product\n"
    "- open: only go to a page or open a record, and nothing else\n"
    "- data: figures or records, even when it also asks you to check what they "
    "mean first\n"
    "- action: change something, including on the page the user is on. Asking to "
    "create, design or build something (an AI agent, a workflow, a campaign) is "
    "action, and so is answering your questions while you design it\n"
    "- live: what is happening right now\n"
    "areas: every part of the product the answer needs, given the conversation "
    "so far. Usually one.\n"
    + "\n".join(f"- {name}: {area.about}" for name, area in areas.AREAS.items())
)


def router_transcript(messages: list[AnyMessage]) -> str:
    """The latest messages as short plain text. Lookup results are left out."""

    lines = []
    for message in messages[-ROUTER_MESSAGES:]:
        text = message_text(message)
        if not text or isinstance(message, ToolMessage):
            continue

        speaker = "User" if isinstance(message, HumanMessage) else "Assistant"
        lines.append(f"{speaker}: {text[:ROUTER_MESSAGE_LIMIT]}")

    return "\n".join(lines)


ModelFactory = Callable[[ModelTier], Any]
Router = Callable[[list[AnyMessage]], Awaitable[RouteDecision | str]]
Summariser = Callable[[str, list[AnyMessage]], Awaitable[str]]


def usable_tools(run: RunContext) -> dict[str, Permitted]:
    """The tools this user may use. Write tools only when the organisation
    lets Ask Kora make changes for their role (ASK-PLAN-52)."""

    allowed = registry.permitted(run.principal)

    if run.writes_allowed:
        return allowed

    return {
        name: item for name, item in allowed.items() if item.spec.kind != ToolKind.WRITE
    }


def offered_tools(state: AskKoraState, run: RunContext | None) -> dict[str, Permitted]:
    """The selected tools this user may still use. Permission is checked
    again here, not trusted from the selection in state."""

    if run is None:
        return {}

    allowed = usable_tools(run)
    return {name: allowed[name] for name in state.get("offered", []) if name in allowed}


def write_calls(calls: list[ToolCall], offered: dict[str, Permitted]) -> list[ToolCall]:
    return [
        call
        for call in calls
        if call["name"] in offered and offered[call["name"]].spec.kind == ToolKind.WRITE
    ]


def current_turn(messages: list[AnyMessage]) -> list[AnyMessage]:
    """The messages since the user's latest message."""

    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], HumanMessage):
            return messages[index + 1 :]
    return list(messages)


def latest_question_id(messages: list[AnyMessage]) -> str | None:
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return message.id
    return None


def latest_question(messages: list[AnyMessage]) -> str:
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return str(message.content)
    return ""


def correction(missing: list[str]) -> HumanMessage:
    """Ask for the answer again, as the next message: the model then reads the
    rest of the conversation back at the lower price."""

    return HumanMessage(
        content=(
            "[Automatic check, not from the user] Your last answer had figures "
            f"that are not in any tool result: {', '.join(missing)}. Rewrite the "
            "answer using only figures from the tool results. If a figure isn't "
            "there, say you don't have it. Reply with the new answer only: don't "
            "mention this check, and don't call tools."
        )
    )


def opened_reply(state: AskKoraState) -> AIMessage | None:
    """The answer to "open …" once the app has opened it. It needs no model."""

    messages = state.get("messages") or []

    if state.get("route") != "open" or state.get("modality") == "voice":
        return None

    asked = messages[-2] if len(messages) > 1 else None
    done = messages[-1] if messages else None
    if not isinstance(asked, AIMessage) or not isinstance(done, ToolMessage):
        return None

    [call, *others] = asked.tool_calls or [None]
    text = str(done.content)

    if call is None or others or call["name"] not in OPENERS:
        return None
    if call["id"] != done.tool_call_id or not text.startswith("Opened "):
        return None

    # A record's result has its id, which means nothing to the user.
    return AIMessage(content=text if call["name"] == "navigate" else "It's open.")


def tool_rounds(messages: list[AnyMessage]) -> int:
    """How many rounds of tool calls the model made for this answer."""

    return sum(
        1
        for message in current_turn(messages)
        if isinstance(message, AIMessage) and message.tool_calls
    )


# The tools that work the screen the user is on (AK21). The app enforces their
# tiers; naming them here only adds the prompt fragment that explains them.
SCREEN_TOOLS = frozenset({"click", "fill_form", "submit_form"})


async def announce_turn(messages: list[AnyMessage], config: RunnableConfig) -> None:
    """Tell the client which question this run answers, and whether it was
    started by that question (ASK-ACT-21). The app lets Kora save on the
    user's behalf only while the question is one the user sent from the app:
    nothing Kora read on a page, in a transcript or in an image can be one."""

    question = latest_question_id(messages)
    if question is None:
        return

    await adispatch_custom_event(
        TURN_EVENT,
        {
            "question_id": question,
            "user_started": isinstance(messages[-1], HumanMessage),
        },
        config=config,
    )


def frontend_tools(state: AskKoraState) -> list[dict[str, Any]]:
    """The run's client-side tools in the OpenAI function format."""

    tools = []
    for action in state.get("copilotkit", {}).get("actions", []) or []:
        name = action.get("name") if isinstance(action, dict) else None
        # render_ui is the runtime's tool for model-written surfaces; Ask Kora
        # shows server-built ones only (ASK-AGUI-22).
        if name is None or name == RENDER_TOOL:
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


def offer(
    tool: str,
    call_id: str,
    data: Any,
    args: dict[str, Any],
    candidates: dict[str, dict[str, Any]],
) -> str:
    """Add the surfaces this result can be shown as to ``candidates`` and
    return the line that tells the model about them."""

    lines = []
    for candidate in select.candidates_for(tool, data, args):
        candidate_id = f"c{len(candidates) + 1}"
        candidates[candidate_id] = {
            "call": call_id,
            "kind": candidate.kind,
            "about": candidate.about,
            "title": candidate.title,
        }

        lines.append(f"{candidate_id}: {candidate.about}")

    if not lines:
        return ""

    return "\nSurfaces you can show with `show`: " + "; ".join(lines) + "."


def build_shown(
    raw_args: Any,
    lookups: dict[str, dict[str, Any]],
    candidates: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]] | None, str]:
    """The surface for a ``show`` call, built from the stored lookups, and
    what to tell the model. Anything unusable leaves the answer as text
    (ASK-UI-03)."""

    operations, content, _recipe = build_shown_with_recipe(
        raw_args, lookups, candidates
    )
    return operations, content


def build_shown_with_recipe(
    raw_args: Any,
    lookups: dict[str, dict[str, Any]],
    candidates: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]] | None, str, list[dict[str, Any]]]:
    """``build_shown``, plus how to build each piece again: the lookup's tool
    and arguments, the surface kind and its title (AK09, saved answers)."""

    request = sanitize.read_show(raw_args, set(candidates))
    if request is None:
        return (
            None,
            "Nothing was shown: no usable candidate ids. Answer in text.",
            [],
        )

    pieces: list[surfaces.Piece] = []
    shown: list[str] = []
    recipe: list[dict[str, Any]] = []
    for candidate_id, title in request.parts:
        entry = candidates[candidate_id]
        lookup = lookups.get(entry["call"])
        if lookup is None:
            continue

        found = select.find(
            lookup["tool"], lookup["data"], lookup["args"], entry["kind"]
        )
        if found is None:
            continue

        title = title or found.title

        try:
            piece = found.build(lookup["data"], lookup["args"], title, entry["call"])
        except KeyError, TypeError, ValueError:
            logger.warning("Ask Kora surface builder failed", exc_info=True)
            continue

        pieces.append(piece)
        shown.append(entry["about"])

        recipe.append(
            {
                "tool": lookup["tool"],
                "args": lookup["args"],
                "kind": entry["kind"],
                "title": title,
            }
        )

    if not pieces:
        return (
            None,
            "Nothing was shown: those lookups are gone. Answer in text.",
            [],
        )

    if request.note:
        tone, text = request.note
        pieces.append(surfaces.Piece("Callout", {"tone": tone, "text": text}))

    try:
        operations = surfaces.surface(pieces)
    except CatalogError:
        logger.warning("Ask Kora surface failed the catalog check", exc_info=True)
        return (
            None,
            "Nothing was shown: the surface couldn't be built. Answer in text.",
            [],
        )

    return (
        operations,
        (
            f"Shown to the user: {'; '.join(shown)}. Now answer in one to three "
            "sentences about what matters; don't repeat every number."
        ),
        recipe,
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
    provider rejects a tool message without a matching tool call. It also
    rejects a tool call without a result, so a call the user left unanswered
    gets one.
    """

    called: set[str] = set()
    waiting: list[str] = []
    kept: list[AnyMessage] = []
    for message in messages:
        if isinstance(message, ToolMessage):
            if message.tool_call_id not in called:
                continue
            if message.tool_call_id in waiting:
                waiting.remove(message.tool_call_id)
        else:
            # A question the user didn't answer (they asked something else
            # instead of picking a chip) still needs a result.
            kept += [
                ToolMessage(content=UNANSWERED, tool_call_id=call_id)
                for call_id in waiting
            ]
            waiting = []

        if isinstance(message, AIMessage):
            ids = [call["id"] or "" for call in message.tool_calls]
            called.update(ids)
            waiting = ids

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


def not_run(calls: list[ToolCall], content: str) -> list[AnyMessage]:
    """A result for every call, so the next model call is valid, and a
    reply that says nothing changed."""

    return [
        *(ToolMessage(content=content, tool_call_id=call["id"]) for call in calls),
        AIMessage(content="I couldn't put that plan together, so nothing changed."),
    ]


def args_feedback(calls: list[ToolCall], mistakes: dict[str, str]) -> list[AnyMessage]:
    """A result for every call: what was wrong, or that the change waits for
    the others to be fixed."""

    waiting = (
        "Not proposed yet: another change in this message has a problem. "
        "Call all the changes again once it's fixed."
    )
    return [
        ToolMessage(
            content=mistakes.get(call["id"] or "", waiting), tool_call_id=call["id"]
        )
        for call in calls
    ]


HELD = "Held for the plan as step {number}. Nothing has changed yet."
HOLD_NOTE = (
    " If the user asked for other changes too, propose them now, all in one "
    "message. Otherwise reply in one short line saying what the plan will "
    "do: the user then approves or rejects it."
)


def held_calls(messages: list[AnyMessage]) -> list[ToolCall]:
    """The changes held for the plan in this turn, in the order proposed."""

    turn = current_turn(messages)
    held = {
        message.tool_call_id
        for message in turn
        if isinstance(message, ToolMessage)
        and str(message.content).startswith("Held for the plan")
    }
    return [
        call
        for message in turn
        if isinstance(message, AIMessage)
        for call in message.tool_calls
        if call["id"] in held
    ]


def same_change(one: ToolCall, other: ToolCall) -> bool:
    return one["name"] == other["name"] and one["args"] == other["args"]


def hold_feedback(calls: list[ToolCall], held: list[ToolCall]) -> list[AnyMessage]:
    """Hold each new change for the plan and say which step it is, so the
    model can add the others the user asked for (a lookup in between makes
    it stop after the first)."""

    messages: list[AnyMessage] = []
    number = len(held)
    for call in calls:
        earlier = next(
            (i for i, done in enumerate(held) if same_change(call, done)), None
        )
        if earlier is not None:
            content = f"Already held as step {earlier + 1}."
        else:
            number += 1
            content = HELD.format(number=number) + HOLD_NOTE

        messages.append(ToolMessage(content=content, tool_call_id=call["id"]))

    return messages


LOOK_UP_FIRST = (
    "Not run: this message mixed lookups and changes. Call the lookups on "
    "their own first; then, in one message, propose every change the user "
    "asked for, using what you found."
)


PLAN_REPLIES = {
    "running": "Running it now. Each step ticks on the plan card as it finishes.",
    "rejected": "OK, I won't make those changes.",
    "cancelled": "Stopped. Nothing was changed.",
}


def plan_outcome(
    calls: list[ToolCall], writes: list[ToolCall], view: dict[str, Any]
) -> list[AnyMessage]:
    """The tool results and reply once the user has decided (ASK-PLAN-UX-21)."""

    status = view["status"]
    if status == "running":
        result = (
            f'The user approved the plan "{view["title"]}". It is running; '
            "don't say it's done: the plan card shows each step's outcome."
        )
    else:
        result = f"The plan was {status}. Nothing was changed."

    write_ids = {call["id"] for call in writes}
    messages: list[AnyMessage] = [
        ToolMessage(
            content=result
            if call["id"] in write_ids
            else "Not run: changes go in a plan on their own; look things up first.",
            tool_call_id=call["id"],
        )
        for call in calls
    ]

    reply = PLAN_REPLIES.get(status, "Nothing was changed.")
    messages.append(AIMessage(content=reply))

    return messages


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

    async def default_router(messages: list[AnyMessage]) -> RouteDecision:
        model = model_factory(ModelTier.FAST)
        _record_model(model)

        return await structured_model(model, RouteDecision).ainvoke(  # type: ignore[return-value]
            [
                SystemMessage(content=ROUTER_PROMPT),
                HumanMessage(content=router_transcript(messages)),
            ],
            QUIET,
        )

    async def default_summariser(previous: str, messages: list[AnyMessage]) -> str:
        model = model_factory(ModelTier.FAST)
        _record_model(model)

        transcript = "\n".join(
            f"{message.type}: {message_text(message)}"
            for message in messages
            if message_text(message)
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

        return message_text(reply)

    route_question = router or default_router
    summarise = summariser or default_summariser

    @noting_failures
    async def ingest(state: AskKoraState, config: RunnableConfig):
        """Prepare the turn: page context, remembered facts and what is on screen.

        Without a run there is no user to check permissions for, so the raw context is
        only cut to length. With one, the page is resolved with that user's access. A
        failed memory lookup is logged and skipped, since the question can still be
        answered.
        """

        raw = notes.context_entry(state, PAGE_CONTEXT_DESCRIPTION)
        screen = notes.context_entry(state, SCREEN_DESCRIPTION) or ""
        screen = screen[:SCREEN_LIMIT]
        run = current_run()
        if run is None:
            # No user to check access for (graph tests): pass the text on.
            page = (raw or "")[:PAGE_CONTEXT_LIMIT]
            return {
                "page_context": page,
                **notes.write(state, page=page, screen=screen, timezone="UTC"),
            }

        await announce_turn(state.get("messages") or [], config)
        parsed = envelope.parse(raw)
        modality = parsed.modality if parsed else "text"
        resolved = await context_note.resolve(parsed, run.principal, run.timezone)
        page = resolved.note[:PAGE_CONTEXT_LIMIT]
        messages = state.get("messages") or []
        latest = messages[-1] if messages else None
        if not isinstance(latest, HumanMessage) or not latest.id:
            return {
                "page_context": page,
                "modality": modality,
                **notes.write(state, page=page, screen=screen),
            }

        try:
            remembered = await memory.relevant(run.principal, str(latest.content))
        except Exception:
            # Memory helps an answer; it never stops one (AK11).
            logger.warning("Memory lookup failed", exc_info=True)
            remembered = []

        earlier = list((state.get("contexts") or {}).values())
        previous = earlier[-1]["label"] if earlier else None
        moved = context_note.changed_line(previous, resolved.label)

        return {
            # A new question: earlier answers' lookups can't be shown again.
            "lookups": {},
            "candidates": {},
            "page_context": page,
            "page_tools": resolved.tools,
            "modality": modality,
            "contexts": {
                latest.id: {"label": resolved.label, "context": resolved.stored}
            },
            **notes.write(
                state,
                page=page,
                screen=screen,
                memories=memory.memory_note(remembered),
                moved=moved,
                timezone=run.timezone,
            ),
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
            decision = await route_question(model_messages(messages))
        except Exception:
            # Routing is an optimisation; answer with tools rather than fail.
            logger.warning("Ask Kora routing failed", exc_info=True)
            decision = "data"

        if isinstance(decision, str):
            return {"route": decision, "route_areas": None}

        return {"route": decision.kind, "route_areas": list(decision.areas)}

    async def question_areas(
        state: AskKoraState, allowed: dict[str, Permitted]
    ) -> list[AreaName]:
        """The areas to offer for this question, with the ones the
        conversation already has."""

        held = areas.ordered(state.get("areas") or [])
        named = state.get("route_areas")
        if held and named == []:
            # "Yes, do that": about what is already being talked about.
            return held

        specs = [item.spec for item in allowed.values()]

        page = [
            areas.area_of(allowed[name].spec) or ""
            for name in state.get("page_tools") or []
            if name in allowed
        ]

        found = await retrieval.areas_for(
            latest_question(state.get("messages") or []), specs, named or []
        )

        return areas.widen(held, [*found, *page])

    @noting_failures
    async def select_tools(state: AskKoraState):
        """Choose which tools the model is offered for this question.

        Returning nothing keeps the last choice, which is what a turn that is still
        running tools needs. A small-talk turn gets no tools unless earlier questions
        already opened some areas. Once the user has asked for a change, change tools
        stay available.
        """

        run = current_run()
        messages = state.get("messages") or []

        if run is None or run.degraded:
            return {"offered": []}
        if not messages or not isinstance(messages[-1], HumanMessage):
            return {}  # the app ran a tool: the same answer goes on

        needs_tools = state.get("route", "data") in NEEDS_TOOLS
        if not needs_tools and not state.get("areas"):
            return {"offered": []}

        allowed = usable_tools(run)
        chosen = areas.ordered(state.get("areas") or [])

        if needs_tools:
            chosen = await question_areas(state, allowed)

        changes = bool(state.get("changes")) or state.get("route") == "action"
        specs = areas.tools_in(
            chosen, [item.spec for item in allowed.values()], changes=changes
        )

        return {
            "areas": chosen,
            "changes": changes,
            "offered": [spec.name for spec in specs],
        }

    def system_prompt(
        state: AskKoraState, *, offered: dict[str, Permitted], capped: bool
    ):
        """Build the instructions for this step.

        ``tools_mode`` tells the model whether it has data tools, should have had them
        but has none, or does not need any. That is what stops it inventing figures
        when no tool is available.
        """

        run = current_run()
        degraded = bool(run and run.degraded)
        needs_tools = state.get("route", "data") in NEEDS_TOOLS

        if offered:
            tools_mode = "data"
        else:
            tools_mode = "none" if needs_tools else ""

        access = ""

        if run is not None and (needs_tools or offered) and not degraded:
            access = access_note(usable_tools(run))

        return prompts.compose(
            role=run.principal.role if run else None,
            organisation_name=run.organisation_name if run else "",
            timezone=run.timezone if run else "UTC",
            tools=tools_mode,
            writes=any(item.spec.kind == ToolKind.WRITE for item in offered.values()),
            building=any(item.spec.domain in BUILDERS for item in offered.values()),
            access=access,
            capped=capped,
            degraded=degraded,
            summary=state.get("summary", ""),
            memory=run is not None,
            voice=state.get("modality") == "voice",
            screen=any(
                tool["function"]["name"] in SCREEN_TOOLS
                for tool in frontend_tools(state)
            ),
            frames=bool(run and run.frames),
        )

    def main_model(
        state: AskKoraState, *, capped: bool
    ) -> tuple[Any, SystemMessage, dict[str, Any]]:
        """The main model with this answer's tools, its system message, and
        which earlier reasoning it can't be sent."""

        run = current_run()
        degraded = bool(run and run.degraded)
        offered = {} if degraded or capped else offered_tools(state, run)
        prompt = system_prompt(state, offered=offered, capped=capped)

        if run is not None:
            run.prompt_hash = prompt.hash

        model = model_factory(ModelTier.MAIN)
        _record_model(model)

        ours = [
            *(item.spec.model_schema() for item in offered.values()),
            *([sanitize.show_tool_schema()] if offered else []),
            # Remembering needs no data, so any route may use it (AK11).
            *(memory_chat.schemas() if run is not None and not degraded else []),
        ]

        tools = [*caching.shared_tools(model, ours), *frontend_tools(state)]
        system = caching.system_message(model, prompt.shared, prompt.personal)
        extra = caching.conversation_cache(model)
        name = getattr(model, "model_name", None) or getattr(model, "model", "")
        reasoning = thinking.note(
            state.get("thinking"),
            thinking.fingerprint(str(name), prompt.text, tools),
            state.get("messages") or [],
            pictures=bool(run and run.frames),
        )

        if tools:
            model = model.bind_tools(tools)

        return (model.bind(**extra) if extra else model), system, reasoning

    def visible_history(
        state: AskKoraState, reasoning: dict[str, Any]
    ) -> list[AnyMessage]:
        history = model_messages(
            thinking.usable(state.get("messages", []), reasoning["upto"])
        )

        if state.get("summary"):
            history = history[state.get("summary_upto", 0) :]

        return notes.with_notes(history, state.get("notes") or {})

    @noting_failures
    async def agent(state: AskKoraState, config: RunnableConfig):
        if reply := opened_reply(state):
            return {"messages": [reply]}

        run = current_run()
        capped = tool_rounds(state.get("messages", [])) >= MAX_TOOL_ROUNDS
        model, system, reasoning = main_model(state, capped=capped)
        # A shared picture goes into this call only, never into the state.
        history = with_frames(
            visible_history(state, reasoning), run.frames if run else []
        )
        response = await model.ainvoke([system, *history], config)

        return {"messages": [response], "thinking": reasoning}

    @noting_failures
    async def run_tools(state: AskKoraState, config: RunnableConfig):
        """Run the model's tool calls and answer each one in order.

        Lookups run together first. Memory calls and "show" calls are then handled one
        at a time, because showing something needs the lookups to be finished. Every
        call gets a ``ToolMessage``, even one for an unknown tool: the model's API
        rejects a conversation with an unanswered call.

        What was looked up is saved against the question, so the answer can say where
        its figures came from.
        """

        run = current_run()
        calls = last_tool_calls(state)
        offered = offered_tools(state, run)
        lookups = dict(state.get("lookups") or {})
        candidates = dict(state.get("candidates") or {})
        looked_up: list[dict[str, Any]] = []
        ran: dict[str, ToolMessage] = {}

        registry_calls = [
            call
            for call in calls
            if call["name"] in offered
            and offered[call["name"]].spec.kind != ToolKind.WRITE
        ]
        if registry_calls and run is not None:
            for outcome in await runner.run_calls(registry_calls, offered, run, config):
                message = outcome.message

                if outcome.ok:
                    tool = message.name or ""
                    lookups[message.tool_call_id] = {
                        "tool": tool,
                        "args": outcome.args,
                        "data": outcome.data,
                    }

                    message.content = str(message.content) + offer(
                        tool,
                        message.tool_call_id,
                        outcome.data,
                        outcome.args,
                        candidates,
                    )

                    looked_up.append(outcome.provenance or {})

                ran[message.tool_call_id] = message

        results: list[ToolMessage] = []
        shown: list[dict[str, Any]] = []
        for call in calls:
            if call["id"] in ran:
                results.append(ran[call["id"]])
                continue

            if call["name"] in memory_chat.NAMES and run is not None:
                messages = state.get("messages") or []
                content = await memory_chat.run(
                    call["name"],
                    call["args"],
                    run.principal,
                    messages,
                    current_turn(messages),
                    latest_question(messages),
                )

                run.tool_calls.append({"tool": call["name"], "status": "ok"})
            elif call["name"] == sanitize.SHOW_TOOL:
                operations, content, recipe = build_shown_with_recipe(
                    call["args"], lookups, candidates
                )
                if operations:
                    await emit_surface(operations, config)
                    shown.append(
                        {
                            "after_tool_call": call["id"],
                            "message": surface_activity(operations),
                            "recipe": recipe,
                        }
                    )

                if run is not None:
                    run.tool_calls.append(
                        {
                            "tool": sanitize.SHOW_TOOL,
                            "status": "ok" if operations else "not_shown",
                        }
                    )
            else:
                content = (
                    f"Tool {call['name']} was not run: there is no such tool for "
                    "this user."
                )

            results.append(ToolMessage(content=content, tool_call_id=call["id"]))

        update: dict[str, Any] = {
            "messages": results,
            "surfaces": shown,
            "lookups": lookups,
            "candidates": candidates,
        }

        question = latest_question_id(state.get("messages") or [])
        if looked_up and question:
            update["provenance"] = {question: looked_up}

        return update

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
        missing = grounding.ungrounded(message_text(answer), results, known_text)
        if not missing:
            return {}

        model, system, reasoning = main_model(state, capped=False)
        reply = await model.ainvoke(
            [system, *visible_history(state, reasoning), correction(missing)], QUIET
        )
        # Same id: the client replaces the streamed draft with this answer.
        text = message_text(reply) or message_text(answer)
        fixed = AIMessage(content=text, id=answer.id)
        if grounding.ungrounded(message_text(fixed), results, known_text):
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
    async def draft_plan(state: AskKoraState):
        """Draft the plan, then wait for the user's decision (ASK-PLAN-11).

        LangGraph runs this node again from the top when it resumes, with
        each ``interrupt`` returning the answer it got: drafting finds the
        plan it drafted, and an approval already made is recognised.
        """

        run = current_run()
        messages = state.get("messages") or []
        calls = last_tool_calls(state)
        writes = write_calls(calls, offered_tools(state, run))
        held = held_calls(messages)
        if run is None or not (writes or held):
            return {"messages": not_run(calls, "Not run: no changes are allowed.")}

        rounds_left = tool_rounds(messages) < MAX_TOOL_ROUNDS
        if len(writes) < len(calls) and rounds_left:
            # Lookups and changes in one message: the changes can't use what
            # the lookups find. Look up first, then propose every change.
            told = {str(call["id"]): LOOK_UP_FIRST for call in calls}
            return {"messages": args_feedback(calls, told)}

        new = [
            call for call in writes if not any(same_change(call, done) for done in held)
        ]
        mistakes = {
            call_id: text
            for call_id, text in drafting.args_mistakes(
                [dict(call) for call in held + new]
            ).items()
            if call_id in {call["id"] for call in new}
        }
        if mistakes and rounds_left:
            # Back to the model to look the record up or ask (after_plan).
            return {"messages": args_feedback(calls, mistakes)}
        if new and rounds_left:
            # Held: the model may add the rest before the user sees the plan.
            return {"messages": hold_feedback(calls, held)}

        last = messages[-1]

        try:
            plan = await drafting.draft_plan(
                principal=run.principal,
                thread_id=run.thread_id,
                timezone_name=run.timezone,
                calls=[dict(call) for call in held + new],
                rationale=message_text(last),
            )
        except drafting.PlanTooLarge as error:
            return {"messages": not_run(calls, f"Not proposed: {error}")}

        error = ""

        while True:
            view = await events.load_view(plan.id)
            if view["status"] != "awaiting_user":
                break

            answer = interrupt(
                {
                    "kind": "plan",
                    "plan_id": view["id"],
                    "revision": view["revision"],
                    "title": view["title"],
                    "plan": view,
                    "error": error,
                }
            )

            decision = answer.get("decision") if isinstance(answer, dict) else None

            try:
                if decision == "approve":
                    await decisions.approve(
                        plan.id, run.principal, int(answer.get("revision") or 0)
                    )
                elif decision == "reject":
                    await decisions.reject(plan.id, run.principal)
                else:
                    error = "Approve or reject the plan."
            except KoraError as failure:
                error = failure.message

        return {"messages": plan_outcome(calls, writes, view)}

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
        # The notes went with the older turns, so the next one says it all again.
        return {"summary": summary, "summary_upto": cut, "noted": {}}

    def after_agent(state: AskKoraState) -> str:
        """Where the graph goes after the model has answered.

        Changes always become a plan for the user to approve, never a direct run,
        including ones held back earlier in the turn. Server tools go to ``tools``.
        When only browser tools were called the server has nothing left to run. A plain
        answer goes to the checks.
        """

        calls = last_tool_calls(state)
        names = {call["name"] for call in calls}

        if write_calls(calls, offered_tools(state, current_run())):
            return "draft_plan"
        if not calls and held_calls(state.get("messages") or []):
            # The model has proposed every change: show the plan.
            return "draft_plan"

        frontend = {tool["function"]["name"] for tool in frontend_tools(state)}
        if names - frontend:
            # Server tools, or a name no tool has: the tools node answers it.
            return "tools"
        if names:
            return "compact"  # a frontend tool, which the client runs

        return "check"

    def after_plan(state: AskKoraState) -> str:
        # Tool results with no reply: the model fixes the calls (args_feedback).
        last = (state.get("messages") or [None])[-1]
        return "agent" if isinstance(last, ToolMessage) else "compact"

    builder = StateGraph(AskKoraState, output_schema=PublicState)
    builder.add_node("ingest", ingest)
    builder.add_node("guard", guard)
    builder.add_node("route", route)
    builder.add_node("select_tools", select_tools)
    builder.add_node("agent", agent)
    builder.add_node("tools", run_tools)
    builder.add_node("draft_plan", draft_plan)
    builder.add_node("check", check)
    builder.add_node("compact", compact)
    builder.add_edge(START, "ingest")
    builder.add_edge("ingest", "guard")
    builder.add_edge("guard", "route")
    builder.add_edge("route", "select_tools")
    builder.add_edge("select_tools", "agent")
    builder.add_conditional_edges(
        "agent", after_agent, ["tools", "draft_plan", "check", "compact"]
    )
    builder.add_edge("tools", "agent")
    builder.add_conditional_edges("draft_plan", after_plan, ["agent", "compact"])
    builder.add_edge("check", "compact")
    builder.add_edge("compact", END)

    return builder.compile(checkpointer=checkpointer)
