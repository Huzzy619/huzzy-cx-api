"""Poll the plane. Health, post-call, jobs, high-risk actions, Ask Kora plans and daily insights, and canvas workflows have work."""

import asyncio

from temporalio.worker import Worker

from temporal_worker.assistant.activities import (
    insight_build,
    insight_deliver,
    plan_finish,
    plan_outline,
    plan_run_step,
)
from temporal_worker.assistant.insight_workflow import DailyInsightWorkflow
from temporal_worker.assistant.plan_workflow import AssistantPlanWorkflow
from temporal_worker.common.activities import queue_ready
from temporal_worker.common.plane import (
    ACTIONS_QUEUE,
    AI_QUEUE,
    ASSISTANT_QUEUE,
    HEALTH_QUEUE,
    IDLE_QUEUES,
    JOBS_QUEUE,
    WORKFLOWS_QUEUE,
)
from temporal_worker.config import connect_temporal
from temporal_worker.dag.activities import execute_dag_node
from temporal_worker.dag.workflow import VisualDagInterpreterWorkflow
from temporal_worker.digital.activities import (
    close_conversation,
    give_up_turn,
    offer_to_people,
    run_text_turn,
)
from temporal_worker.digital.workflow import DigitalAgentWorkflow
from temporal_worker.health.activities import ping
from temporal_worker.health.workflow import HealthPingWorkflow
from temporal_worker.hra.activities import (
    execute_ledger,
    open_approvals,
    reconcile_ledger,
    reject_action,
    validate_policy,
)
from temporal_worker.hra.workflow import HighRiskActionWorkflow
from temporal_worker.notifications.activities import dispatch_notification
from temporal_worker.postcall.activities import (
    ensure_transcript_redacted,
    extract_core_wrapup,
    extract_deep,
    finalize_postcall,
    grade_qa,
    index_interaction,
    push_summary_ready,
)
from temporal_worker.postcall.workflow import PostCallEnrichmentWorkflow


async def main() -> None:
    """Run one worker per queue in this process, until it is stopped.

    Separate queues keep slow AI jobs from holding up approvals and live
    conversations. Queues that have no work yet still get a worker, so they can be
    seen as ready.
    """

    client = await connect_temporal()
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
            index_interaction,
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

    assistant = Worker(
        client,
        task_queue=ASSISTANT_QUEUE,
        workflows=[AssistantPlanWorkflow, DailyInsightWorkflow],
        activities=[
            plan_outline,
            plan_run_step,
            plan_finish,
            insight_build,
            insight_deliver,
        ],
    )

    canvas = Worker(
        client,
        task_queue=WORKFLOWS_QUEUE,
        workflows=[VisualDagInterpreterWorkflow, DigitalAgentWorkflow],
        activities=[
            execute_dag_node,
            run_text_turn,
            give_up_turn,
            offer_to_people,
            close_conversation,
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
        assistant.run(),
        canvas.run(),
        *(worker.run() for worker in idle),
    )


if __name__ == "__main__":
    asyncio.run(main())
