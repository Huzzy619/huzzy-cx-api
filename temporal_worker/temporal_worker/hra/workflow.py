"""HighRiskActionWorkflow. No I/O, clocks, or randomness in this module."""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from temporal_worker.hra.activities import (
        execute_ledger,
        open_approvals,
        reconcile_ledger,
        reject_action,
        validate_policy,
    )

_RETRY = RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=1))
_ONCE = RetryPolicy(maximum_attempts=1)
_TIMEOUT = timedelta(seconds=30)


@workflow.defn
class HighRiskActionWorkflow:
    def __init__(self) -> None:
        self.stage = "started"
        self.required: list[str] = []
        self.approvals: list[dict] = []
        self.rejected = False

    @workflow.run
    async def run(
        self, request_id: str, organisation_id: str, correlation_id: str
    ) -> dict:
        """Take a high-risk action from request to approval to the ledger.

        Waits for every required role or one rejection, up to the policy's time limit.
        Silence counts as a rejection. The ledger step is tried once only, because
        repeating it could move money twice.
        """

        payload = {
            "request_id": request_id,
            "organisation_id": organisation_id,
            "correlation_id": correlation_id,
        }

        self.stage = "validate"

        checked = await workflow.execute_activity(
            validate_policy,
            payload,
            start_to_close_timeout=_TIMEOUT,
            retry_policy=_RETRY,
        )
        if not checked.get("ok"):
            self.stage = "rejected"
            return {"status": "rejected"}

        self.required = list(checked.get("roles") or [])
        sla_hours = int(checked.get("sla_hours") or 24)
        self.stage = "open"

        await workflow.execute_activity(
            open_approvals,
            payload,
            start_to_close_timeout=_TIMEOUT,
            retry_policy=_RETRY,
        )

        self.stage = "waiting"
        timed_out = False

        try:
            await workflow.wait_condition(
                self._ready,
                timeout=timedelta(hours=sla_hours),
            )
        except TimeoutError:
            timed_out = True

        if timed_out or self.rejected or not self._covered():
            self.stage = "rejected"
            reason = "sla" if timed_out else "signal"
            await workflow.execute_activity(
                reject_action,
                {**payload, "reason": reason},
                start_to_close_timeout=_TIMEOUT,
                retry_policy=_RETRY,
            )

            return {"status": "rejected"}

        self.stage = "execute"

        outcome = await workflow.execute_activity(
            execute_ledger,
            payload,
            start_to_close_timeout=_TIMEOUT,
            retry_policy=_ONCE,
        )
        if outcome.get("outcome") == "unknown":
            self.stage = "reconcile"
            outcome = await workflow.execute_activity(
                reconcile_ledger,
                payload,
                start_to_close_timeout=_TIMEOUT,
                retry_policy=_RETRY,
            )

        self.stage = str(outcome.get("outcome") or "failed")
        return outcome

    @workflow.signal(name="approval.granted")
    async def approval_granted(self, payload: dict | None = None) -> None:
        self.approvals.append(payload or {})

    @workflow.signal(name="approval.rejected")
    async def approval_rejected(self, payload: dict | None = None) -> None:
        self.rejected = True
        self.approvals.append(payload or {})

    @workflow.query(name="get_hra_status")
    def get_hra_status(self) -> str:
        return self.stage

    def _ready(self) -> bool:
        return self.rejected or self._covered()

    def _covered(self) -> bool:
        granted = {
            item.get("role")
            for item in self.approvals
            if item.get("decision") == "approved" and item.get("role")
        }
        return set(self.required).issubset(granted)
