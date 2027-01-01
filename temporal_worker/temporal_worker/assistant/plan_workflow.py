"""AssistantPlanWorkflow: run an approved plan's steps (ASK-PLAN-20, 23).

No I/O, clocks or randomness here. A step that was running when a worker
died runs again; Django checks what already happened first, by the step's
idempotency key, so nothing is done twice (ASK-PLAN-21, 22).

A high-risk step waits for someone else's approval. Steps that need it wait
too; the others go ahead. The workflow looks at waiting steps again when
Django signals that an approver decided, and at least every few minutes, so
a decision lost on the way (or a deadline passing) is still noticed.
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
FIRST_CHECK = timedelta(seconds=30)
LONGEST_WAIT = timedelta(minutes=5)
SETTLED = {"succeeded", "failed", "skipped", "cancelled"}


@workflow.defn
class AssistantPlanWorkflow:
    def __init__(self) -> None:
        self.current: int | None = None
        self.nudged = False

    @workflow.run
    async def run(self, plan_id: str, organisation_id: str) -> dict:
        payload = {"plan_id": plan_id, "organisation_id": organisation_id}
        outline = await workflow.execute_activity(
            plan_outline,
            payload,
            start_to_close_timeout=_TIMEOUT,
            retry_policy=_RETRY,
        )

        open_steps = [_step(item) for item in outline.get("steps") or []]
        wait = FIRST_CHECK

        while open_steps:
            open_steps = await self._pass(payload, open_steps)
            if not open_steps:
                break

            self.nudged = False

            try:
                await workflow.wait_condition(lambda: self.nudged, timeout=wait)
            except TimeoutError:
                pass

            wait = min(wait * 2, LONGEST_WAIT)

        self.current = None

        return await workflow.execute_activity(
            plan_finish,
            payload,
            start_to_close_timeout=_TIMEOUT,
            retry_policy=_RETRY,
        )

    async def _pass(self, payload: dict, open_steps: list[dict]) -> list[dict]:
        """Run each step that can run now. Returns those still open."""

        still_open: list[dict] = []
        for step in open_steps:
            waiting_on = {other["index"] for other in still_open}
            if waiting_on & set(step["depends_on"]):
                still_open.append(step)
                continue

            self.current = step["index"]

            result = await workflow.execute_activity(
                plan_run_step,
                {**payload, "index": step["index"]},
                start_to_close_timeout=_TIMEOUT,
                retry_policy=_RETRY,
            )
            if (result or {}).get("status") not in SETTLED:
                still_open.append(step)

        return still_open

    @workflow.signal(name="step_decided")
    def step_decided(self) -> None:
        self.nudged = True

    @workflow.query(name="current_step")
    def current_step(self) -> int | None:
        return self.current


def _step(item) -> dict:
    """Outline items are {index, depends_on}; plans started before AK08 gave
    bare indexes."""

    if isinstance(item, dict):
        return {"index": item["index"], "depends_on": item.get("depends_on") or []}
    return {"index": item, "depends_on": []}
