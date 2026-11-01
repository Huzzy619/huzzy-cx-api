"""Poll ``kora.health`` and run HealthPingWorkflow."""

from __future__ import annotations

import asyncio
import os

from temporalio.client import Client
from temporalio.worker import Worker

from temporal_worker.activities import ping
from temporal_worker.workflows import HealthPingWorkflow


async def main() -> None:
    address = os.environ.get("TEMPORAL_ADDRESS", "localhost:7233")
    namespace = os.environ.get("TEMPORAL_NAMESPACE", "default")
    task_queue = os.environ.get("TEMPORAL_TASK_QUEUE", "kora.health")
    client = await Client.connect(address, namespace=namespace)
    worker = Worker(
        client,
        task_queue=task_queue,
        workflows=[HealthPingWorkflow],
        activities=[ping],
    )
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
