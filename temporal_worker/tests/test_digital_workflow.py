"""DigitalAgentWorkflow: turns, HITL, escalation, idempotent outbound."""

from __future__ import annotations

import asyncio

from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from temporal_worker.digital_activities import (
    escalate_to_queue,
    run_digital_turn,
    send_digital_message,
)
from temporal_worker.digital_workflow import DigitalAgentWorkflow


def test_digital_reply_and_hitl_approve(monkeypatch):
    asyncio.run(_reply_and_hitl(monkeypatch))


def test_digital_escalation(monkeypatch):
    asyncio.run(_escalation(monkeypatch))


def test_digital_idempotent_outbound_key(monkeypatch):
    asyncio.run(_idempotent_outbound(monkeypatch))


def _patch_http(monkeypatch, *, turns=None, sends=None, escalated=None):
    turns = turns if turns is not None else []
    sends = sends if sends is not None else []
    escalated = escalated if escalated is not None else []

    async def _post(path: str, body: dict) -> dict:
        if path.endswith("/trace"):
            return {"ok": True}
        if path.endswith("/reply"):
            sends.append(str(body.get("idempotency_key") or ""))
            return {"status": "sent", "duplicate": False, "message_id": "m"}
        if path.endswith("/escalate"):
            escalated.append(body)
            return {"status": "reserved", "queue_id": "q1"}
        return {"ok": True}

    async def _post_tools(path: str, body: dict) -> dict:
        return {"status": "ok", "speech_hint": "ok"}

    monkeypatch.setattr("temporal_worker.digital_activities._post", _post)
    monkeypatch.setattr("temporal_worker.digital_activities._post_tools", _post_tools)

    # Force deterministic routes via langgraph state helpers.
    def _llm(state):
        body = (state.get("inbound_body") or "").lower()
        if "refund" in body or "approve" in body:
            return {
                **state,
                "reply": "Need approval",
                "needs_approval": True,
                "escalate": False,
            }
        if "human" in body or "escalate" in body:
            return {
                **state,
                "reply": "Connecting you",
                "needs_approval": False,
                "escalate": True,
            }
        return {
            **state,
            "reply": f"Echo: {state.get('inbound_body')}",
            "needs_approval": False,
            "escalate": False,
        }

    monkeypatch.setattr("temporal_worker.digital_activities._llm", _llm)
    return turns, sends, escalated


async def _reply_and_hitl(monkeypatch) -> None:
    _, sends, _ = _patch_http(monkeypatch)
    async with await WorkflowEnvironment.start_time_skipping() as env:
        async with Worker(
            env.client,
            task_queue="test-digital",
            workflows=[DigitalAgentWorkflow],
            activities=[run_digital_turn, send_digital_message, escalate_to_queue],
        ):
            handle = await env.client.start_workflow(
                DigitalAgentWorkflow.run,
                args=["ix-1", "org-1", "corr", None],
                id="digital:ix-1",
                task_queue="test-digital",
            )
            await _until(handle, "waiting_message")
            await handle.signal(
                "message.received",
                {
                    "message_id": "m2",
                    "body": "please refund",
                    "customer_key": "u1",
                },
            )
            await _until(handle, "waiting_approval")
            await handle.signal("approval.granted", {})
            await _until(handle, "waiting_message")
            status = await handle.query("get_digital_status")
            assert status["turns"] >= 1
            assert any(s.startswith("digital-out:") for s in sends)


async def _escalation(monkeypatch) -> None:
    _, _, escalated = _patch_http(monkeypatch)
    async with await WorkflowEnvironment.start_time_skipping() as env:
        async with Worker(
            env.client,
            task_queue="test-digital-esc",
            workflows=[DigitalAgentWorkflow],
            activities=[run_digital_turn, send_digital_message, escalate_to_queue],
        ):
            handle = await env.client.start_workflow(
                DigitalAgentWorkflow.run,
                args=[
                    "ix-2",
                    "org-1",
                    "corr",
                    {
                        "message_id": "m1",
                        "body": "human please",
                        "customer_key": "u1",
                    },
                ],
                id="digital:ix-2",
                task_queue="test-digital-esc",
            )
            result = await handle.result()
            assert result["status"] == "escalated"
            assert escalated


async def _idempotent_outbound(monkeypatch) -> None:
    _, sends, _ = _patch_http(monkeypatch)
    async with await WorkflowEnvironment.start_time_skipping() as env:
        async with Worker(
            env.client,
            task_queue="test-digital-idem",
            workflows=[DigitalAgentWorkflow],
            activities=[run_digital_turn, send_digital_message, escalate_to_queue],
        ):
            handle = await env.client.start_workflow(
                DigitalAgentWorkflow.run,
                args=[
                    "ix-3",
                    "org-1",
                    "corr",
                    {
                        "message_id": "stable-msg",
                        "body": "hi",
                        "customer_key": "u1",
                    },
                ],
                id="digital:ix-3",
                task_queue="test-digital-idem",
            )
            await _until(handle, "waiting_message")
            assert sends == ["digital-out:stable-msg"]


async def _until(handle, stage: str) -> None:
    for _ in range(80):
        status = await handle.query("get_digital_status")
        if status.get("stage") == stage:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"workflow did not reach {stage}")
