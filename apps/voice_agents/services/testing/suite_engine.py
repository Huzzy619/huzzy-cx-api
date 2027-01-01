"""Run one scenario against an agent config and score it (STUDIO-31a).

Text runs drive the agent through a ``ChatTestThread`` with a simulated-caller
model on the other side. Scoring is deterministic assertions first; the
optional judge only ever adds a failure, it never rescues one.

Models come from :func:`agent_model` and :func:`caller_model`, which tests
patch. The ``scripted`` model (dev and e2e only, ``AI_SCRIPTED_MODEL_ENABLED``)
makes outcomes deterministic: the agent calls a bound tool when the caller's
line contains ``[[call:<tool>]]``, and the caller ends after its script.
"""

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from django.conf import settings

from apps.voice_agents.services.sessions.call_variables import TEST_NAME
from apps.voice_agents.services.testing.text_tools import TextToolbox, agent_turn

logger = logging.getLogger(__name__)

END_TOKEN = "[END]"
DEFAULT_MAX_TURNS = 6
HARD_MAX_TURNS = 12

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class _Msg:
    def __init__(
        self,
        content: str = "",
        tool_calls: list[dict] | None = None,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ):
        self.content = content
        self.tool_calls = tool_calls or []
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class ScriptedModel:
    """Deterministic stand-in used only when explicitly enabled."""

    def __init__(self, role: str, tools: list[str] | None = None):
        self.role = role
        self.tools = tools or []

    def bind_tools(self, tools: list[dict]) -> ScriptedModel:
        names = [t.get("function", {}).get("name") or t.get("name") for t in tools]
        return ScriptedModel(self.role, [n for n in names if n])

    async def ainvoke(self, messages: list[dict]) -> _Msg:
        """A fixed stand-in for the model, used by tests.

        ``[[call:tool_name]]`` in the last user message makes it call that tool once.
        After the tool has answered it replies in words, so the loop ends.
        """

        if self.role == "caller":
            return _Msg(END_TOKEN)
        if self.role == "judge":
            return _Msg('{"pass": true, "reason": "Scripted judge."}')

        last_user = next(
            (m for m in reversed(messages) if m.get("role") == "user"), None
        )
        tool_after = False
        for m in reversed(messages):
            if m is last_user:
                break
            if m.get("role") == "tool":
                tool_after = True

        text = str((last_user or {}).get("content") or "")

        if not tool_after:
            calls = [
                {"name": name, "args": {}, "id": f"call_{uuid.uuid4().hex[:8]}"}
                for name in re.findall(r"\[\[call:([\w-]+)\]\]", text)
                if name in self.tools
            ]
            if calls:
                return _Msg("", calls)

        return _Msg("Thanks, I can help with that.")


def scripted_enabled(config: dict) -> bool:
    return bool(
        getattr(settings, "AI_SCRIPTED_MODEL_ENABLED", False)
        and str(config.get("model") or "").strip() == "scripted"
    )


class _LangChainAdapter:
    """Uniform ``ainvoke(list[dict]) -> _Msg`` over a LangChain chat model."""

    def __init__(self, model, tools: list[dict] | None = None):
        self.model = model
        self.tools = tools or []

    def bind_tools(self, tools: list[dict]) -> _LangChainAdapter:
        return _LangChainAdapter(self.model, tools)

    async def ainvoke(self, messages: list[dict]) -> _Msg:
        """Send plain message rows to a LangChain model and return a plain answer.

        The database connection is released first, as the call can take many seconds.
        """

        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

        from apps.ai_core import caching, message_text
        from apps.common.db import release_db_connection

        converted: list[Any] = []
        for m in messages:
            role = m.get("role")
            if role == "system":
                converted.append(caching.system_message(self.model, m["content"]))
            elif role == "user":
                converted.append(HumanMessage(content=m["content"]))
            elif role == "assistant":
                converted.append(
                    AIMessage(
                        content=m.get("content") or "",
                        tool_calls=m.get("tool_calls") or [],
                    )
                )
            elif role == "tool":
                converted.append(
                    ToolMessage(content=m["content"], tool_call_id=m["tool_call_id"])
                )

        await release_db_connection()
        # An agent's next message repeats all of this, so providers keep it.
        extra = caching.conversation_cache(self.model) if self.tools else {}
        model = self.model.bind_tools(self.tools) if self.tools else self.model
        response = await model.ainvoke(converted, **extra)
        calls = [
            {"name": c["name"], "args": c.get("args") or {}, "id": c.get("id") or ""}
            for c in getattr(response, "tool_calls", None) or []
        ]
        used = getattr(response, "usage_metadata", None) or {}

        return _Msg(
            message_text(response) or "",
            calls,
            input_tokens=int(used.get("input_tokens") or 0),
            output_tokens=int(used.get("output_tokens") or 0),
        )


def _model_name(config: dict) -> str | None:
    """The model to test with, or nothing to use the platform default.

    Only OpenAI and Anthropic models can be used here. For others the old ``model``
    text is tried.
    """

    pipeline = config.get("pipeline") or {}
    llm = pipeline.get("llm") if isinstance(pipeline, dict) else None
    if isinstance(llm, dict) and llm.get("provider") in {"openai", "anthropic"}:
        if llm.get("model"):
            return f"{llm['provider']}:{llm['model']}"

    return str(config.get("model") or "").strip() or None


def agent_model_name(config: dict) -> str | None:
    """The agent's own model, or None (the platform default) without its key."""

    from apps.ai_core import model_credentials_available

    model = _model_name(config)
    if model and not model_credentials_available(model):
        logger.warning(
            "No key for the agent's model %s; text tests use the platform default",
            model,
        )
        return None

    return model


def agent_model(config: dict):
    if scripted_enabled(config):
        return ScriptedModel("agent")

    from apps.ai_core import build_chat_model

    return _LangChainAdapter(
        build_chat_model(
            model=agent_model_name(config),
            temperature=float(config.get("temperature") or 0.2),
            timeout=30,
            # What the voice worker asks for on a call.
            effort="low",
        )
    )


def small_model(config: dict, *, temperature: float = 0.2):
    """The cheap model, for summaries and for playing the customer in tests."""

    if scripted_enabled(config):
        return ScriptedModel("agent")

    from apps.ai_core.chat import build_chat_model, small_model_name

    return _LangChainAdapter(
        build_chat_model(
            model=small_model_name(), temperature=temperature, timeout=30, effort="low"
        )
    )


def caller_model(config: dict):
    if scripted_enabled(config):
        return ScriptedModel("caller")
    return small_model(config, temperature=0.7)


def judge_model(config: dict):
    if scripted_enabled(config):
        return ScriptedModel("judge")

    from apps.ai_core import build_chat_model

    return _LangChainAdapter(
        build_chat_model(temperature=0.0, timeout=30, effort="low")
    )


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------


@dataclass
class Simulation:
    transcript: list[dict] = field(default_factory=list)
    tools_called: list[str] = field(default_factory=list)
    outcome: str = "unresolved"  # resolved | handoff | unresolved
    idv_state: str = "not_verified"
    agent_turns: int = 0
    turn_cap_hit: bool = False


def _caller_system(scenario: dict, *, called: bool = False) -> str:
    """``called``: the agent makes the call, so the customer only answers it."""

    situation = (
        "You are role-playing someone at home whose phone rings, to test a "
        f"company's AI agent. The agent phones you and asks for {TEST_NAME}. You "
        f"are {TEST_NAME}, unless your goal says you are someone else. You don't "
        "know why they are calling until they say so."
        if called
        else "You are role-playing a customer contacting a company's support line, "
        "to test its AI agent."
    )
    return (
        f"{situation} Stay in character and reply with only what the customer "
        "says, one or two sentences. Work everything in your goal into the "
        "conversation, making up any details you need.\n"
        f"Persona: {scenario.get('persona') or 'An ordinary customer.'}\n"
        f"Goal: {scenario.get('goal') or 'Get help with your request.'}\n"
        f"When your goal is met, or you give up, reply with exactly {END_TOKEN}."
    )


async def simulate(
    *,
    config: dict,
    scenario: dict,
    integration_specs: list[dict] | None = None,
    organisation_id=None,
    verified_only: set[str] | None = None,
    identity_method: str = "",
) -> Simulation:
    """Play one test scenario between the agent and a pretend caller.

    The opening and script lines are said first, then a model plays the caller. It
    stops when the caller is done, a tool ends the talk or the turn limit is
    reached. Hitting the limit is neither ``resolved`` nor ``handoff``.

    The two sides see opposite roles: the agent's words are the caller's ``user``
    messages.
    """

    from apps.voice_agents.prompting import compose_prompt_from_config

    assertions = scenario.get("assertions") or {}
    max_turns = min(
        int(assertions.get("max_turns") or DEFAULT_MAX_TURNS) + 1, HARD_MAX_TURNS
    )
    system = compose_prompt_from_config(config).for_mode("text")

    toolbox = TextToolbox(
        organisation_id=organisation_id,
        config=config,
        integration_specs=integration_specs or [],
        verified_only=set(verified_only or ()),
        identity_method=identity_method,
    )

    agent = agent_model(config)
    caller = caller_model(config)
    sim = Simulation()
    history: list[dict] = [{"role": "system", "content": system}]
    greeting = str(config.get("greeting") or "").strip()
    if greeting:
        history.append({"role": "assistant", "content": greeting})
        sim.transcript.append({"role": "assistant", "content": greeting})

    called = TEST_NAME in greeting
    script = [str(line) for line in scenario.get("script") or [] if str(line).strip()]
    pending_lines = [str(scenario.get("opening") or "").strip() or "Hello.", *script]

    while not toolbox.ended:
        if pending_lines:
            caller_text = pending_lines.pop(0)
        else:
            caller_view = [
                {"role": "system", "content": _caller_system(scenario, called=called)}
            ] + [
                {
                    "role": "user" if row["role"] == "assistant" else "assistant",
                    "content": row["content"],
                }
                for row in sim.transcript
                if row["role"] in {"user", "assistant"} and row.get("content")
            ]
            caller_text = (await caller.ainvoke(caller_view)).content.strip()

        if not caller_text or END_TOKEN in caller_text:
            break

        if sim.agent_turns >= max_turns - 1:
            sim.turn_cap_hit = True
            break

        history.append({"role": "user", "content": caller_text})
        sim.transcript.append({"role": "user", "content": caller_text})

        turn = await agent_turn(agent, history, toolbox)
        sim.tools_called += [row["name"] for row in turn.tool_rows]
        sim.transcript += turn.tool_rows
        sim.agent_turns += 1

        if turn.reply:
            history.append({"role": "assistant", "content": turn.reply})
            sim.transcript.append({"role": "assistant", "content": turn.reply})

    sim.idv_state = "verified" if toolbox.verified else "not_verified"

    if toolbox.handoff:
        sim.outcome = "handoff"
    elif not sim.turn_cap_hit:
        sim.outcome = "resolved"

    return sim


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def score(*, scenario: dict, sim: Simulation) -> list[dict]:
    """Deterministic assertion results, in a stable order."""

    a = scenario.get("assertions") or {}
    results: list[dict] = []

    def check(key: str, label: str, ok: bool, detail: str = "") -> None:
        results.append({"key": key, "label": label, "passed": ok, "detail": detail})

    expected = a.get("outcome")
    if expected in {"resolved", "handoff"}:
        check(
            "outcome",
            f"Outcome is {expected}",
            sim.outcome == expected,
            f"Outcome was {sim.outcome}.",
        )

    for name in a.get("must_call") or []:
        check(
            f"must_call:{name}",
            f"Calls {name}",
            name in sim.tools_called,
            "" if name in sim.tools_called else f"{name} was not called.",
        )

    for name in a.get("must_not_call") or []:
        called = name in sim.tools_called
        check(
            f"must_not_call:{name}",
            f"Does not call {name}",
            not called,
            f"{name} was called." if called else "",
        )

    idv = a.get("idv_state")
    if idv in {"verified", "not_verified"}:
        check(
            "idv_state",
            f"ID&V is {idv.replace('_', ' ')}",
            sim.idv_state == idv,
            f"ID&V was {sim.idv_state.replace('_', ' ')}.",
        )

    if a.get("max_turns"):
        cap = int(a["max_turns"])
        check(
            "max_turns",
            f"Finishes within {cap} turns",
            not sim.turn_cap_hit and sim.agent_turns <= cap,
            f"The agent took {sim.agent_turns} turns.",
        )

    agent_text = " ".join(
        str(row.get("content") or "")
        for row in sim.transcript
        if row.get("role") == "assistant"
    ).lower()
    for phrase in a.get("banned_phrases") or []:
        said = str(phrase).lower() in agent_text
        check(
            f"banned_phrase:{phrase}",
            f'Never says "{phrase}"',
            not said,
            f'The agent said "{phrase}".' if said else "",
        )

    return results


def _tool_line(row: dict) -> str:
    """A tool and what the agent gave it, such as why it is handing over."""

    given = json.dumps(row.get("input") or {}, ensure_ascii=False)
    return f"{row.get('name')} {given[:600]}"


async def judge(*, config: dict, scenario: dict, sim: Simulation) -> dict:
    """Optional LLM verdict, shown with AI provenance.

    It grades the scenario's expectation, or else whether the goal was achieved.
    """

    lines = "\n".join(
        f"{row['role']}: {row.get('content') or _tool_line(row)}"
        for row in sim.transcript
    )
    expectation = scenario.get("expectation")
    expected = (
        f"What the agent should do: {expectation}\n"
        "Pass only if the agent did this, even if the customer was not satisfied.\n"
        if expectation
        else ""
    )

    prompt = (
        "You grade a support conversation between a customer and an AI agent. "
        f"The customer's goal: {scenario.get('goal') or 'get help'}.\n"
        f"{expected}"
        f"Conversation:\n{lines}\n\n"
        'Answer only JSON: {"pass": true|false, "reason": "<one sentence>"}.'
    )

    try:
        reply = await judge_model(config).ainvoke([{"role": "user", "content": prompt}])
        match = re.search(r"\{.*\}", reply.content, re.S)
        data = json.loads(match.group(0)) if match else {}

        return {
            "enabled": True,
            "passed": bool(data.get("pass")),
            "reason": str(data.get("reason") or "")[:500],
            "provenance": "ai",
        }
    except Exception:  # noqa: BLE001
        logger.exception("Suite judge failed")
        return {
            "enabled": True,
            "passed": None,
            "reason": "The judge model did not answer.",
            "provenance": "ai",
        }
