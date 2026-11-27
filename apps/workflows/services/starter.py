"""Start VisualDagInterpreterWorkflow from the outbox consumer.

The client is constructed only when TEMPORAL_WORKFLOWS is temporal.
The published graph is workflow input, so a later publish cannot change it.
"""

import logging

from django.conf import settings

from apps.common.db import release_db_connection

logger = logging.getLogger(__name__)

WORKFLOWS_QUEUE = "kora.workflows"
WORKFLOW = "VisualDagInterpreterWorkflow"


def dag_workflow_id(run_id) -> str:
    return f"dagrun:{run_id}"


async def start_dag_workflow(*, run_id, organisation_id, correlation_id: str) -> str:
    mode = str(getattr(settings, "TEMPORAL_WORKFLOWS", "temporal") or "temporal")
    if mode != "temporal":
        return "skipped"
    from apps.workflows.services.runs import load_run

    run = await load_run(organisation_id=organisation_id, run_id=run_id)
    return await _start(
        run_id=str(run.id),
        organisation_id=str(organisation_id),
        correlation_id=correlation_id or str(run.correlation_id),
        dag=run.dag_version.dag_json,
        state=run.state_json or {},
    )


async def _start(*, run_id, organisation_id, correlation_id, dag, state) -> str:
    from temporalio.client import Client
    from temporalio.common import WorkflowIDConflictPolicy
    from temporalio.exceptions import WorkflowAlreadyStartedError

    workflow_id = dag_workflow_id(run_id)
    await release_db_connection()
    client = await Client.connect(
        settings.TEMPORAL_ADDRESS,
        namespace=settings.TEMPORAL_NAMESPACE,
    )
    try:
        await client.start_workflow(
            WORKFLOW,
            args=[run_id, organisation_id, correlation_id, dag, state],
            id=workflow_id,
            task_queue=WORKFLOWS_QUEUE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
    except WorkflowAlreadyStartedError:
        logger.info("workflow run exists id=%s", workflow_id)
        return "exists"
    return "started"
