"""DailyInsightWorkflow: build one organisation's digest, then send it
(ASK-DI-01). Both activities are idempotent in Django, so a retry or a
second start for the same day does nothing twice."""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from temporal_worker.assistant.activities import insight_build, insight_deliver

_RETRY = RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=10))


@workflow.defn
class DailyInsightWorkflow:
    @workflow.run
    async def run(self, organisation_id: str, day: str, force: bool = False) -> dict:
        payload = {"organisation_id": organisation_id, "date": day, "force": force}
        built = await workflow.execute_activity(
            insight_build,
            payload,
            # Detectors and up to ten model calls.
            start_to_close_timeout=timedelta(minutes=10),
            retry_policy=_RETRY,
        )
        if (built or {}).get("status") != "ready":
            return built

        return await workflow.execute_activity(
            insight_deliver,
            payload,
            start_to_close_timeout=timedelta(minutes=5),
            retry_policy=_RETRY,
        )
