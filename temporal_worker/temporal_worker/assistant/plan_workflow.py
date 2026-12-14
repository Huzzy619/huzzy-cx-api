"""AssistantPlanWorkflow: run an approved plan's steps in order (ASK-PLAN-20).

No I/O, clocks or randomness here. A step that was running when a worker
died runs again; Django checks what already happened first, by the step's
idempotency key, so nothing is done twice (ASK-PLAN-21, 22).
"""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from temporal_worker.assistant.activities import (
        plan_finish,
        plan_outline,
        plan_run_step,
    )

_RETRY = RetryPolicy(maximum_attempts=5, initial_interval=timedelta(seconds=1))
_TIMEOUT = timedelta(seconds=90)


@workflow.defn
class AssistantPlanWorkflow:
    def __init__(self) -> None:
        self.current: int | None = None

    @workflow.run
    async def run(self, plan_id: str, organisation_id: str) -> dict:
        payload = {"plan_id": plan_id, "organisation_id": organisation_id}
        outline = await workflow.execute_activity(
            plan_outline,
            payload,
            start_to_close_timeout=_TIMEOUT,
            retry_policy=_RETRY,
        )
        for index in outline.get("steps") or []:
            self.current = index
            await workflow.execute_activity(
                plan_run_step,
                {**payload, "index": index},
                start_to_close_timeout=_TIMEOUT,
                retry_policy=_RETRY,
            )
        self.current = None
        return await workflow.execute_activity(
            plan_finish,
            payload,
            start_to_close_timeout=_TIMEOUT,
            retry_policy=_RETRY,
        )

    @workflow.query(name="current_step")
    def current_step(self) -> int | None:
        return self.current
