"""HealthPingWorkflow. No I/O belongs in this module."""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from temporal_worker.activities import ping


@workflow.defn
class HealthPingWorkflow:
    @workflow.run
    async def run(self, token: str, delay_seconds: int) -> str:
        activity_kwargs: dict = {
            "args": [token, delay_seconds],
            "start_to_close_timeout": timedelta(seconds=max(delay_seconds, 0) + 30),
        }
        if delay_seconds > 0:
            activity_kwargs["heartbeat_timeout"] = timedelta(seconds=2)
        return await workflow.execute_activity(ping, **activity_kwargs)
