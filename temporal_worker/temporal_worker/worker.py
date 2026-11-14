"""Poll the plane. Health, post-call, jobs, high-risk actions, and canvas workflows have work."""

from __future__ import annotations

import asyncio
import os

from temporalio.client import Client
from temporalio.worker import Worker

from temporal_worker.activities import ping
from temporal_worker.dag_activities import execute_dag_node
from temporal_worker.dag_workflow import VisualDagInterpreterWorkflow
from temporal_worker.digital_activities import (
    escalate_to_queue,
    run_digital_turn,
    send_digital_message,
)
from temporal_worker.digital_workflow import DigitalAgentWorkflow
from temporal_worker.hra_activities import (
    execute_ledger,
    open_approvals,
    reconcile_ledger,
    reject_action,
    validate_policy,
)
from temporal_worker.hra_workflow import HighRiskActionWorkflow
from temporal_worker.notify_activities import dispatch_notification
from temporal_worker.plane import (
    ACTIONS_QUEUE,
    AI_QUEUE,
    HEALTH_QUEUE,
    IDLE_QUEUES,
    JOBS_QUEUE,
    WORKFLOWS_QUEUE,
)
from temporal_worker.postcall_activities import (
    ensure_transcript_redacted,
    extract_core_wrapup,
    extract_deep,
    finalize_postcall,
    grade_qa,
    push_summary_ready,
    queue_ready,
)
from temporal_worker.postcall_workflow import PostCallEnrichmentWorkflow
from temporal_worker.workflows import HealthPingWorkflow


async def main() -> None:
    address = os.environ.get("TEMPORAL_ADDRESS", "localhost:7233")
    namespace = os.environ.get("TEMPORAL_NAMESPACE", "default")
    client = await Client.connect(address, namespace=namespace)
    health = Worker(
        client,
        task_queue=HEALTH_QUEUE,
        workflows=[HealthPingWorkflow],
        activities=[ping],
    )
    ai = Worker(
        client,
        task_queue=AI_QUEUE,
        workflows=[PostCallEnrichmentWorkflow],
        activities=[
            ensure_transcript_redacted,
            extract_core_wrapup,
            push_summary_ready,
            extract_deep,
            grade_qa,
            finalize_postcall,
        ],
    )
    jobs = Worker(
        client,
        task_queue=JOBS_QUEUE,
        workflows=[],
        activities=[dispatch_notification],
    )
    actions = Worker(
        client,
        task_queue=ACTIONS_QUEUE,
        workflows=[HighRiskActionWorkflow],
        activities=[
            validate_policy,
            open_approvals,
            execute_ledger,
            reconcile_ledger,
            reject_action,
        ],
    )
    canvas = Worker(
        client,
        task_queue=WORKFLOWS_QUEUE,
        workflows=[VisualDagInterpreterWorkflow, DigitalAgentWorkflow],
        activities=[
            execute_dag_node,
            run_digital_turn,
            send_digital_message,
            escalate_to_queue,
        ],
    )
    idle = [
        Worker(client, task_queue=queue, workflows=[], activities=[queue_ready])
        for queue in IDLE_QUEUES
    ]
    await asyncio.gather(
        health.run(),
        ai.run(),
        jobs.run(),
        actions.run(),
        canvas.run(),
        *(worker.run() for worker in idle),
    )


if __name__ == "__main__":
    asyncio.run(main())
