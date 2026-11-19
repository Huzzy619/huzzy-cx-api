"""Digital agent Activities. LangGraph runs here; Workflow stays I/O-free."""

import os
import uuid
from typing import Any, TypedDict, cast

from temporalio import activity

from temporal_worker.common import kora_http
from temporal_worker.common.activity_http import activity_post


class DigitalState(TypedDict, total=False):
    interaction_id: str
    organisation_id: str
    correlation_id: str
    inbound_body: str
    customer_key: str
    message_id: str
    reply: str
    needs_approval: bool
    escalate: bool
    tool_calls: list[dict[str, Any]]
    tool_results: list[dict[str, Any]]
    decision_trace: list[dict[str, Any]]
    blocked: bool
    reason: str


def _state_org_id(state: DigitalState) -> str:
    return str(state.get("organisation_id") or "")


def _state_interaction_id(state: DigitalState) -> str:
    return str(state.get("interaction_id") or "")


async def _post(path: str, body: dict) -> dict:
    return await activity_post(path, body, timeout=30.0)


async def _guardrails(state: DigitalState) -> DigitalState:
    body = (state.get("inbound_body") or "").strip()
    trace = list(state.get("decision_trace") or [])
    if not body:
        trace.append({"node": "guardrails", "ok": False, "reason": "empty"})
        return {**state, "blocked": True, "reason": "empty", "decision_trace": trace}

    try:
        decision = await _post(
            "/internal/messaging/decide-guardrails",
            {
                "organisation_id": _state_org_id(state),
                "body": body,
            },
        )
    except Exception as exc:  # noqa: BLE001
        # Safety-critical: block when the guardrail service is unavailable.
        trace.append(
            {
                "node": "guardrails",
                "ok": False,
                "reason": "policy",
                "source": "jev_miss",
                "error": str(exc)[:200],
            }
        )
        return {
            **state,
            "blocked": True,
            "reason": "policy",
            "reply": "I can’t help with that. A teammate can assist if you need.",
            "decision_trace": trace,
        }

    if decision.get("blocked"):
        entry = decision.get("trace") or {
            "node": "guardrails",
            "ok": False,
            "reason": decision.get("reason") or "policy",
        }
        trace.append(entry)
        return {
            **state,
            "blocked": True,
            "reason": str(decision.get("reason") or "policy"),
            "reply": str(
                decision.get("reply")
                or "I can’t help with that. A teammate can assist if you need."
            ),
            "decision_trace": trace,
        }

    trace.append(decision.get("trace") or {"node": "guardrails", "ok": True})
    return {**state, "blocked": False, "decision_trace": trace}


async def _llm(state: DigitalState) -> DigitalState:
    if state.get("blocked"):
        return state
    body = (state.get("inbound_body") or "").strip()
    trace = list(state.get("decision_trace") or [])
    tool_calls: list[dict[str, Any]] = []
    needs_approval = False
    escalate = False
    reply = ""

    try:
        decision = await _post(
            "/internal/messaging/decide-route",
            {
                "organisation_id": _state_org_id(state),
                "body": body,
            },
        )
        route = str(decision.get("route") or "reply")
        entry = decision.get("trace") or {
            "node": "digital_route",
            "route": route,
            "source": decision.get("source"),
        }
        trace.append(entry)
    except Exception as exc:  # noqa: BLE001
        route = "reply"
        trace.append(
            {
                "node": "digital_route",
                "route": "reply",
                "source": "jev_miss",
                "error": str(exc)[:200],
            }
        )

    if route == "escalate":
        escalate = True
        reply = "Connecting you with a teammate now."
    elif route == "hitl":
        needs_approval = True
        reply = "I need supervisor approval before I can proceed with that."
    elif route == "tools":
        tool_calls.append(
            {
                "tool_name": "transaction_status",
                "parameters": {"query": body[:200]},
                "idempotency_key": f"digital:{state.get('message_id') or uuid.uuid4()}",
            }
        )
        reply = "Let me check that for you."
    else:
        reply = (
            "Thanks for your message. I’m here to help — "
            "tell me more about what you need."
        )

    return {
        **state,
        "reply": reply,
        "needs_approval": needs_approval,
        "escalate": escalate,
        "tool_calls": tool_calls,
        "decision_trace": trace,
    }


async def _post_tools(path: str, body: dict) -> dict:
    """Tool proxy uses VoiceWorkerAuth; prefer VOICE_WORKER_TOKEN."""

    token = os.environ.get("VOICE_WORKER_TOKEN") or kora_http.worker_token()
    return await kora_http.post(path, body, token=token, timeout=30.0)


async def _tools(state: DigitalState) -> DigitalState:
    if state.get("blocked") or not state.get("tool_calls"):
        return state
    results: list[dict[str, Any]] = []
    for call in state.get("tool_calls") or []:
        try:
            result = await _post_tools(
                "/internal/tools/execute",
                {
                    "organisation_id": _state_org_id(state),
                    "interaction_id": _state_interaction_id(state),
                    "correlation_id": state.get("correlation_id") or "",
                    "tool_name": call.get("tool_name"),
                    "parameters": call.get("parameters") or {},
                    "idempotency_key": call.get("idempotency_key") or str(uuid.uuid4()),
                },
            )
        except Exception as exc:  # noqa: BLE001
            result = {"status": "error", "speech_hint": str(exc)}
        results.append(result)
        hint = ""
        if isinstance(result, dict):
            hint = str(result.get("speech_hint") or "")
        if hint:
            state = {
                **state,
                "reply": hint,
            }
    trace = list(state.get("decision_trace") or [])
    trace.append({"node": "tools", "count": len(results)})
    return {**state, "tool_results": results, "decision_trace": trace}


async def _run_langgraph(state: DigitalState) -> DigitalState:
    """Prefer LangGraph StateGraph; fall back to the same node sequence."""

    try:
        from langgraph.graph import END, START, StateGraph

        graph = StateGraph(DigitalState)
        graph.add_node("guardrails", _guardrails)
        graph.add_node("llm", _llm)
        graph.add_node("tools", _tools)
        graph.add_edge(START, "guardrails")
        graph.add_edge("guardrails", "llm")
        graph.add_edge("llm", "tools")
        graph.add_edge("tools", END)
        compiled = graph.compile()
        return cast(DigitalState, await compiled.ainvoke(state))
    except ImportError:
        state = await _guardrails(state)
        state = await _llm(state)
        state = await _tools(state)
        return state


@activity.defn
async def run_digital_turn(payload: dict) -> dict:
    state: DigitalState = {
        "interaction_id": str(payload["interaction_id"]),
        "organisation_id": str(payload["organisation_id"]),
        "correlation_id": str(payload.get("correlation_id") or ""),
        "inbound_body": str(payload.get("body") or ""),
        "customer_key": str(payload.get("customer_key") or ""),
        "message_id": str(payload.get("message_id") or ""),
        "decision_trace": [],
    }
    result = await _run_langgraph(state)
    turn_id = str(payload.get("message_id") or uuid.uuid4())
    try:
        await _post(
            "/internal/messaging/trace",
            {
                "organisation_id": _state_org_id(result),
                "interaction_id": _state_interaction_id(result),
                "correlation_id": result.get("correlation_id") or "",
                "trace": {
                    "turn_id": turn_id,
                    "nodes": result.get("decision_trace") or [],
                    "route": (
                        "escalate"
                        if result.get("escalate")
                        else "hitl"
                        if result.get("needs_approval")
                        else "reply"
                    ),
                },
            },
        )
    except Exception:  # noqa: BLE001
        activity.logger.exception("decision_trace persist failed")
    return {
        "reply": result.get("reply") or "",
        "needs_approval": bool(result.get("needs_approval")),
        "escalate": bool(result.get("escalate")),
        "blocked": bool(result.get("blocked")),
        "decision_trace": result.get("decision_trace") or [],
        "tool_results": result.get("tool_results") or [],
    }


@activity.defn
async def send_digital_message(payload: dict) -> dict:
    return await _post(
        "/internal/messaging/reply",
        {
            "organisation_id": payload["organisation_id"],
            "interaction_id": payload["interaction_id"],
            "correlation_id": payload.get("correlation_id") or "",
            "body": payload.get("body") or "",
            "idempotency_key": payload.get("idempotency_key") or "",
            "template_name": payload.get("template_name"),
        },
    )


@activity.defn
async def escalate_to_queue(payload: dict) -> dict:
    return await _post(
        "/internal/messaging/escalate",
        {
            "organisation_id": payload["organisation_id"],
            "interaction_id": payload["interaction_id"],
            "correlation_id": payload.get("correlation_id") or "",
            "queue_id": payload.get("queue_id"),
            "reason": payload.get("reason") or "digital_agent_handoff",
        },
    )
