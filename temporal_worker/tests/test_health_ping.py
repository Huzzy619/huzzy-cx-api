"""In-process HealthPingWorkflow. Does not need a Compose Temporal server."""

from __future__ import annotations

import asyncio

from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from temporal_worker.activities import ping
from temporal_worker.workflows import HealthPingWorkflow


def test_health_ping_returns_pong():
    asyncio.run(_run())


async def _run() -> None:
    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        Worker(
            env.client,
            task_queue="kora.health",
            workflows=[HealthPingWorkflow],
            activities=[ping],
        ),
    ):
        result = await env.client.execute_workflow(
            HealthPingWorkflow.run,
            args=["local", 0],
            id="health-ping-test",
            task_queue="kora.health",
        )
    assert result == "pong:local"
