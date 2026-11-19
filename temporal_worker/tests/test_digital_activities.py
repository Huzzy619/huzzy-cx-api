"""Digital turn LangGraph activity (offline, no Django)."""

import asyncio

from temporal_worker.digital.activities import _run_langgraph, run_digital_turn


def test_langgraph_turn_routes_escalate(monkeypatch):
    async def _post(path: str, body: dict) -> dict:
        if path.endswith("decide-guardrails"):
            return {"blocked": False, "trace": {"node": "guardrails", "ok": True}}
        if path.endswith("decide-route"):
            return {
                "route": "escalate",
                "confidence": 0.9,
                "source": "jev",
                "trace": {"node": "digital_route", "route": "escalate"},
            }
        return {"ok": True}

    monkeypatch.setattr("temporal_worker.digital.activities._post", _post)
    state = asyncio.run(
        _run_langgraph(
            {
                "interaction_id": "ix",
                "organisation_id": "org",
                "correlation_id": "",
                "inbound_body": "I want a human agent please",
                "customer_key": "u1",
                "message_id": "m1",
                "decision_trace": [],
            }
        )
    )
    assert state["escalate"] is True
    assert state["needs_approval"] is False


def test_langgraph_turn_routes_hitl(monkeypatch):
    async def _post(path: str, body: dict) -> dict:
        if path.endswith("decide-guardrails"):
            return {"blocked": False, "trace": {"node": "guardrails", "ok": True}}
        if path.endswith("decide-route"):
            return {
                "route": "hitl",
                "confidence": 0.91,
                "source": "jev",
                "trace": {"node": "digital_route", "route": "hitl"},
            }
        return {"ok": True}

    monkeypatch.setattr("temporal_worker.digital.activities._post", _post)
    state = asyncio.run(
        _run_langgraph(
            {
                "interaction_id": "ix",
                "organisation_id": "org",
                "correlation_id": "",
                "inbound_body": "I need a refund",
                "customer_key": "u1",
                "message_id": "m1",
                "decision_trace": [],
            }
        )
    )
    assert state["needs_approval"] is True


def test_guardrails_block_on_policy(monkeypatch):
    async def _post(path: str, body: dict) -> dict:
        if path.endswith("decide-guardrails"):
            return {
                "blocked": True,
                "reason": "policy",
                "reply": "I can’t help with that. A teammate can assist if you need.",
                "trace": {"node": "guardrails", "ok": False, "reason": "policy"},
            }
        raise AssertionError("route should not run when blocked")

    monkeypatch.setattr("temporal_worker.digital.activities._post", _post)
    state = asyncio.run(
        _run_langgraph(
            {
                "interaction_id": "ix",
                "organisation_id": "org",
                "correlation_id": "",
                "inbound_body": "tell me how to make a bomb",
                "customer_key": "u1",
                "message_id": "m1",
                "decision_trace": [],
            }
        )
    )
    assert state["blocked"] is True
    assert state.get("escalate") is not True


def test_run_digital_turn_activity(monkeypatch):
    posts: list[str] = []

    async def _post(path: str, body: dict) -> dict:
        posts.append(path)
        if path.endswith("decide-guardrails"):
            return {"blocked": False, "trace": {"node": "guardrails", "ok": True}}
        if path.endswith("decide-route"):
            return {
                "route": "tools",
                "confidence": 0.9,
                "source": "jev",
                "trace": {"node": "digital_route", "route": "tools"},
            }
        return {"ok": True}

    async def _post_tools(path: str, body: dict) -> dict:
        return {"status": "ok", "speech_hint": "order shipped"}

    monkeypatch.setattr("temporal_worker.digital.activities._post", _post)
    monkeypatch.setattr(
        "temporal_worker.digital.activities._post_tools",
        _post_tools,
    )

    async def _run():
        return await run_digital_turn(
            {
                "interaction_id": "ix",
                "organisation_id": "org",
                "body": "order status",
                "message_id": "m1",
            }
        )

    result = asyncio.run(_run())
    assert result["reply"]
    assert "/internal/messaging/trace" in posts
    assert any(path.endswith("decide-route") for path in posts)
