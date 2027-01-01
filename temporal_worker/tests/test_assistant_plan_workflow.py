"""The plan workflow runs each step once, in order, then finishes; a step
activity that fails once is retried and still runs the step once in Django
(the idempotency key is Django's job, so here it only has to be retried)."""

import asyncio

from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from temporal_worker.assistant.activities import (
    plan_finish,
    plan_outline,
    plan_run_step,
)
from temporal_worker.assistant.plan_workflow import AssistantPlanWorkflow


def test_runs_steps_in_order_and_retries(monkeypatch):
    calls: list[str] = []
    failed_once: set[int] = set()

    async def _post(path: str, body: dict, **_kwargs) -> dict:
        if path.endswith("/outline"):
            calls.append("outline")
            return {"status": "running", "steps": [0, 2]}

        if path.endswith("/run-step"):
            index = body["index"]
            if index == 2 and index not in failed_once:
                failed_once.add(index)
                raise RuntimeError("worker lost the connection")

            calls.append(f"step:{index}")
            return {"status": "succeeded"}

        calls.append("finish")
        return {"status": "succeeded"}

    monkeypatch.setattr("temporal_worker.assistant.activities.activity_post", _post)
    result = asyncio.run(_run())
    assert result == {"status": "succeeded"}
    assert calls == ["outline", "step:0", "step:2", "finish"]


async def _run() -> dict:
    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        Worker(
            env.client,
            task_queue="kora.assistant",
            workflows=[AssistantPlanWorkflow],
            activities=[plan_outline, plan_run_step, plan_finish],
        ),
    ):
        return await env.client.execute_workflow(
            AssistantPlanWorkflow.run,
            args=["plan-1", "org"],
            id="assistant-plan:plan-1",
            task_queue="kora.assistant",
        )


def test_waits_for_approval_and_holds_back_steps_that_need_it(monkeypatch):
    """Step 0 waits for an approver; step 1 needs it, step 2 doesn't. Step 2
    runs at once; step 1 runs only after step 0 is approved and done."""

    calls: list[str] = []
    checks = {"count": 0}

    async def _post(path: str, body: dict, **_kwargs) -> dict:
        if path.endswith("/outline"):
            return {
                "status": "running",
                "steps": [
                    {"index": 0, "depends_on": []},
                    {"index": 1, "depends_on": [0]},
                    {"index": 2, "depends_on": []},
                ],
            }

        if path.endswith("/run-step"):
            index = body["index"]
            calls.append(f"step:{index}")

            if index == 0:
                checks["count"] += 1
                if checks["count"] < 3:
                    return {"status": "awaiting_approval"}

            return {"status": "succeeded"}

        calls.append("finish")
        return {"status": "succeeded"}

    monkeypatch.setattr("temporal_worker.assistant.activities.activity_post", _post)
    result = asyncio.run(_run())
    assert result == {"status": "succeeded"}

    assert calls == [
        "step:0",
        "step:2",
        "step:0",
        "step:0",
        "step:1",
        "finish",
    ]
