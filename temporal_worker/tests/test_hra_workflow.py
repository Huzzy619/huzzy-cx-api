"""Approval wait takes the granted branch and the rejected branch."""

from __future__ import annotations

import asyncio

from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from temporal_worker.hra_activities import (
    execute_ledger,
    open_approvals,
    reconcile_ledger,
    reject_action,
    validate_policy,
)
from temporal_worker.hra_workflow import HighRiskActionWorkflow


def test_approval_wait_branches(monkeypatch):
    calls: list[str] = []

    async def _post(path: str, body: dict) -> dict:
        calls.append(f"{body['request_id']}:{path}")
        if path.endswith("/validate"):
            return {"ok": True, "roles": ["supervisor"], "sla_hours": 1}
        if path.endswith("/execute"):
            return {"outcome": "succeeded"}
        return {"ok": True, "status": "rejected"}

    monkeypatch.setattr("temporal_worker.hra_activities._post", _post)
    asyncio.run(_run())
    assert "approve:/internal/actions/execute" in calls
    assert "reject:/internal/actions/execute" not in calls
    assert any(
        item.endswith("/reject") and item.startswith("reject:") for item in calls
    )


async def _run() -> None:
    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        Worker(
            env.client,
            task_queue="kora.actions",
            workflows=[HighRiskActionWorkflow],
            activities=[
                validate_policy,
                open_approvals,
                execute_ledger,
                reconcile_ledger,
                reject_action,
            ],
        ),
    ):
        granted = await env.client.start_workflow(
            HighRiskActionWorkflow.run,
            args=["approve", "org", "corr"],
            id="hra:approve",
            task_queue="kora.actions",
        )
        await granted.signal(
            "approval.granted",
            {"role": "supervisor", "decision": "approved", "approver_user_id": "u"},
        )
        assert (await granted.result())["outcome"] == "succeeded"
        rejected = await env.client.start_workflow(
            HighRiskActionWorkflow.run,
            args=["reject", "org", "corr"],
            id="hra:reject",
            task_queue="kora.actions",
        )
        await rejected.signal(
            "approval.rejected",
            {"role": "supervisor", "decision": "rejected", "approver_user_id": "u"},
        )
        assert (await rejected.result())["status"] == "rejected"
