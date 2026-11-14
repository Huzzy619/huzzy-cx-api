"""Digital turn LangGraph activity (offline, no Django)."""

from __future__ import annotations

import asyncio

from temporal_worker.digital_activities import _run_langgraph, run_digital_turn


def test_langgraph_turn_routes_escalate():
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


def test_langgraph_turn_routes_hitl():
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


def test_run_digital_turn_activity(monkeypatch):
    posts: list[str] = []

    async def _post(path: str, body: dict) -> dict:
        posts.append(path)
        return {"ok": True}

    async def _post_tools(path: str, body: dict) -> dict:
        return {"status": "ok", "speech_hint": "order shipped"}

    monkeypatch.setattr("temporal_worker.digital_activities._post", _post)
    monkeypatch.setattr(
        "temporal_worker.digital_activities._post_tools",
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
