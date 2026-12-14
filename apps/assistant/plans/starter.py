"""Start an approved plan's workflow, from the outbox consumer (ASK-PLAN-20).

``ASSISTANT_PLAN_EXECUTOR`` picks where steps run: ``temporal`` (the
``AssistantPlanWorkflow`` on ``kora.assistant``) or ``inline`` (this process,
for tests and set-ups without a worker).
"""

import logging

from django.conf import settings

from apps.common.db import release_db_connection

logger = logging.getLogger(__name__)

ASSISTANT_QUEUE = "kora.assistant"
WORKFLOW = "AssistantPlanWorkflow"


def plan_workflow_id(plan_id) -> str:
    return f"assistant-plan:{plan_id}"


async def start_plan(*, plan_id, organisation_id) -> str:
    mode = str(getattr(settings, "ASSISTANT_PLAN_EXECUTOR", "temporal") or "temporal")
    if mode == "inline":
        from apps.assistant.plans.execution import execute_plan_inline

        await execute_plan_inline(plan_id)
        return "inline"
    if mode != "temporal":
        return "skipped"
    return await _start(str(plan_id), str(organisation_id))


async def _start(plan_id: str, organisation_id: str) -> str:
    from temporalio.common import WorkflowIDConflictPolicy
    from temporalio.exceptions import WorkflowAlreadyStartedError

    from apps.common.temporal import connect_temporal

    workflow_id = plan_workflow_id(plan_id)
    await release_db_connection()
    client = await connect_temporal()
    try:
        await client.start_workflow(
            WORKFLOW,
            args=[plan_id, organisation_id],
            id=workflow_id,
            task_queue=ASSISTANT_QUEUE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
    except WorkflowAlreadyStartedError:
        logger.info("plan workflow exists id=%s", workflow_id)
        return "exists"
    return "started"
