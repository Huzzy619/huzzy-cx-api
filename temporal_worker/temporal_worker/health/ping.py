"""Start one HealthPingWorkflow and wait for it.

A non-zero ``--delay-seconds`` sleeps inside the activity so the worker can be
killed mid-ping. Restart the worker; this command still prints ``pong:<token>``.
"""

import argparse
import asyncio
import uuid

from temporal_worker.config import connect_temporal, load_config
from temporal_worker.health.workflow import HealthPingWorkflow


async def main() -> None:
    parser = argparse.ArgumentParser(description="Execute HealthPingWorkflow")
    parser.add_argument("--token", default="local")
    parser.add_argument("--delay-seconds", type=int, default=0)
    parser.add_argument("--workflow-id", default="")
    args = parser.parse_args()

    config = load_config()
    workflow_id = args.workflow_id or f"health-ping-{uuid.uuid4()}"

    client = await connect_temporal(config)
    print(f"workflow_id={workflow_id}", flush=True)

    result = await client.execute_workflow(
        HealthPingWorkflow.run,
        args=[args.token, args.delay_seconds],
        id=workflow_id,
        task_queue=config.temporal_task_queue,
    )

    print(result, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
