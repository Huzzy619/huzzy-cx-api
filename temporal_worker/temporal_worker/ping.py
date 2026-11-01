"""Start one HealthPingWorkflow and wait for it.

A non-zero ``--delay-seconds`` sleeps inside the activity so the worker can be
killed mid-ping. Restart the worker; this command still prints ``pong:<token>``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import uuid

from temporalio.client import Client

from temporal_worker.workflows import HealthPingWorkflow


async def main() -> None:
    parser = argparse.ArgumentParser(description="Execute HealthPingWorkflow")
    parser.add_argument("--token", default="local")
    parser.add_argument("--delay-seconds", type=int, default=0)
    parser.add_argument("--workflow-id", default="")
    args = parser.parse_args()

    address = os.environ.get("TEMPORAL_ADDRESS", "localhost:7233")
    namespace = os.environ.get("TEMPORAL_NAMESPACE", "default")
    task_queue = os.environ.get("TEMPORAL_TASK_QUEUE", "kora.health")
    workflow_id = args.workflow_id or f"health-ping-{uuid.uuid4()}"

    client = await Client.connect(address, namespace=namespace)
    print(f"workflow_id={workflow_id}", flush=True)
    result = await client.execute_workflow(
        HealthPingWorkflow.run,
        args=[args.token, args.delay_seconds],
        id=workflow_id,
        task_queue=task_queue,
    )
    print(result, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
