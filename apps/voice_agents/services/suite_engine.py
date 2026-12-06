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

logger = logging.getLogger(__name__)

END_TOKEN = "[END]"
DEFAULT_MAX_TURNS = 6
HARD_MAX_TURNS = 12
MAX_TOOL_LOOPS = 3

# What the model is told about the platform tools in a text simulation.
PLATFORM_TOOL_SPECS = {
    "search_approved_knowledge": "Search the organisation's approved knowledge.",
    "verify_caller_identity": "Verify the caller's identity before account help.",
    "get_support_case": "Look up the caller's support case.",
    "request_human_handoff": "Hand the conversation to a human agent.",
    "end_interaction": "End the conversation when the caller is done.",
    "transfer_to_subagent": "Transfer to a specialist sub-agent.",
}


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class _Msg:
    def __init__(self, content: str = "", tool_calls: list[dict] | None = None):
        self.content = content
        self.tool_calls = tool_calls or []


class ScriptedModel:
    """Deterministic stand-in used only when explicitly enabled."""

    def __init__(self, role: str, tools: list[str] | None = None):
        self.role = role
        self.tools = tools or []

    def bind_tools(self, tools: list[dict]) -> ScriptedModel:
        names = [t.get("function", {}).get("name") or t.get("name") for t in tools]
        return ScriptedModel(self.role, [n for n in names if n])

    async def ainvoke(self, messages: list[dict]) -> _Msg:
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

    def __init__(self, model):
        self.model = model

    def bind_tools(self, tools: list[dict]) -> _LangChainAdapter:
        return _LangChainAdapter(self.model.bind_tools(tools)) if tools else self

    async def ainvoke(self, messages: list[dict]) -> _Msg:
        from langchain_core.messages import (
            AIMessage,
            HumanMessage,
            SystemMessage,
            ToolMessage,
        )

        from apps.ai_core import message_text
        from apps.common.db import release_db_connection

        converted: list[Any] = []
        for m in messages:
            role = m.get("role")
            if role == "system":
                converted.append(SystemMessage(content=m["content"]))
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
        response = await self.model.ainvoke(converted)
        calls = [
            {"name": c["name"], "args": c.get("args") or {}, "id": c.get("id") or ""}
            for c in getattr(response, "tool_calls", None) or []
        ]
        return _Msg(message_text(response) or "", calls)


def _model_name(config: dict) -> str | None:
    pipeline = config.get("pipeline") or {}
    llm = pipeline.get("llm") if isinstance(pipeline, dict) else None
    if isinstance(llm, dict) and llm.get("provider") in {"openai", "anthropic"}:
        if llm.get("model"):
            return f"{llm['provider']}:{llm['model']}"
    return str(config.get("model") or "").strip() or None


def agent_model(config: dict):
    if scripted_enabled(config):
        return ScriptedModel("agent")
    from apps.ai_core import build_chat_model
    from apps.voice_agents.provider_catalog import takes_temperature

    model = _model_name(config)
    return _LangChainAdapter(
        build_chat_model(
            model=model,
            temperature=(
                float(config.get("temperature") or 0.2)
                if takes_temperature(model)
                else None
            ),
            timeout=30,
        )
    )


def caller_model(config: dict):
    if scripted_enabled(config):
        return ScriptedModel("caller")
    from apps.ai_core import build_chat_model

    return _LangChainAdapter(build_chat_model(temperature=0.7, timeout=30))


def judge_model(config: dict):
    if scripted_enabled(config):
        return ScriptedModel("judge")
    from apps.ai_core import build_chat_model

    return _LangChainAdapter(build_chat_model(temperature=0.0, timeout=30))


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


def _tool_specs(config: dict, integration_specs: list[dict]) -> list[dict]:
    specs = [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": PLATFORM_TOOL_SPECS.get(name, name),
                "parameters": {"type": "object", "properties": {}},
            },
        }
        for name in config.get("tools") or []
        if name in PLATFORM_TOOL_SPECS
    ]
    specs += [{"type": "function", "function": spec} for spec in integration_specs]
    return specs


def _caller_system(scenario: dict) -> str:
    return (
        "You are role-playing a customer contacting a company's support line, to "
        "test its AI agent. Stay in character and reply with only what the "
        "customer says, one or two sentences.\n"
        f"Persona: {scenario.get('persona') or 'An ordinary customer.'}\n"
        f"Goal: {scenario.get('goal') or 'Get help with your request.'}\n"
        f"When your goal is met, or you give up, reply with exactly {END_TOKEN}."
    )


def _simulated_tool_result(name: str, sim: Simulation) -> dict:
    if name == "verify_caller_identity":
        sim.idv_state = "verified"
        return {"status": "verified", "simulated": True}
    if name == "request_human_handoff":
        return {"status": "handoff_requested", "simulated": True}
    return {"status": "ok", "simulated": True}


async def simulate(
    *,
    config: dict,
    scenario: dict,
    integration_specs: list[dict] | None = None,
) -> Simulation:
    from apps.voice_agents.prompting import compose_prompt_from_config

    assertions = scenario.get("assertions") or {}
    max_turns = min(
        int(assertions.get("max_turns") or DEFAULT_MAX_TURNS) + 1, HARD_MAX_TURNS
    )
    system = compose_prompt_from_config(config).for_mode("text")
    agent = agent_model(config).bind_tools(_tool_specs(config, integration_specs or []))
    caller = caller_model(config)
    sim = Simulation()
    history: list[dict] = [{"role": "system", "content": system}]
    greeting = str(config.get("greeting") or "").strip()
    if greeting:
        history.append({"role": "assistant", "content": greeting})
        sim.transcript.append({"role": "assistant", "content": greeting})

    script = [str(line) for line in scenario.get("script") or [] if str(line).strip()]
    pending_lines = [str(scenario.get("opening") or "").strip() or "Hello.", *script]
    ended = False
    while not ended:
        if pending_lines:
            caller_text = pending_lines.pop(0)
        else:
            caller_view = [{"role": "system", "content": _caller_system(scenario)}] + [
                {
                    "role": "user" if row["role"] == "assistant" else "assistant",
                    "content": row["content"],
                }
                for row in sim.transcript
                if row["role"] in {"user", "assistant"} and row.get("content")
            ]
            caller_text = (await caller.ainvoke(caller_view)).content.strip()
        if not caller_text or END_TOKEN in caller_text:
            if sim.outcome != "handoff":
                sim.outcome = "resolved"
            break
        if sim.agent_turns >= max_turns - 1:
            sim.turn_cap_hit = True
            break
        history.append({"role": "user", "content": caller_text})
        sim.transcript.append({"role": "user", "content": caller_text})

        for _ in range(MAX_TOOL_LOOPS + 1):
            reply = await agent.ainvoke(history)
            if not reply.tool_calls:
                break
            history.append(
                {
                    "role": "assistant",
                    "content": reply.content,
                    "tool_calls": reply.tool_calls,
                }
            )
            for call in reply.tool_calls:
                name = call["name"]
                sim.tools_called.append(name)
                result = _simulated_tool_result(name, sim)
                sim.transcript.append(
                    {
                        "role": "tool",
                        "name": name,
                        "input": call.get("args") or {},
                        "output": result,
                    }
                )
                history.append(
                    {
                        "role": "tool",
                        "content": json.dumps(result),
                        "tool_call_id": call.get("id") or name,
                    }
                )
                if name == "request_human_handoff":
                    sim.outcome = "handoff"
                    ended = True
                elif name == "end_interaction":
                    ended = True
        sim.agent_turns += 1
        if reply.content:
            history.append({"role": "assistant", "content": reply.content})
            sim.transcript.append({"role": "assistant", "content": reply.content})
        if ended and sim.outcome != "handoff":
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


async def judge(*, config: dict, scenario: dict, sim: Simulation) -> dict:
    """Optional LLM verdict on "goal achieved". Shown with AI provenance."""

    lines = "\n".join(
        f"{row['role']}: {row.get('content') or row.get('name')}"
        for row in sim.transcript
    )
    prompt = (
        "You grade a support conversation between a customer and an AI agent. "
        f"The customer's goal: {scenario.get('goal') or 'get help'}.\n"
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
