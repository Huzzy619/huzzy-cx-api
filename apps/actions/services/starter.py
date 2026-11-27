"""Start HighRiskActionWorkflow from the outbox consumer.

The client is constructed only when TEMPORAL_HRA is temporal.
"""

import logging

from django.conf import settings

from apps.common.db import release_db_connection

logger = logging.getLogger(__name__)

ACTIONS_QUEUE = "kora.actions"
WORKFLOW = "HighRiskActionWorkflow"


def hra_workflow_id(request_id) -> str:
    return f"hra:{request_id}"


async def start_hra_workflow(
    *, request_id, organisation_id, correlation_id: str
) -> str:
    mode = str(getattr(settings, "TEMPORAL_HRA", "temporal") or "temporal")
    if mode != "temporal":
        return "skipped"
    return await _start(
        request_id=str(request_id),
        organisation_id=str(organisation_id),
        correlation_id=correlation_id or "",
    )


async def _start(*, request_id: str, organisation_id: str, correlation_id: str) -> str:
    from temporalio.client import Client
    from temporalio.common import WorkflowIDConflictPolicy
    from temporalio.exceptions import WorkflowAlreadyStartedError

    workflow_id = hra_workflow_id(request_id)
    await release_db_connection()
    client = await Client.connect(
        settings.TEMPORAL_ADDRESS,
        namespace=settings.TEMPORAL_NAMESPACE,
    )
    try:
        await client.start_workflow(
            WORKFLOW,
            args=[request_id, organisation_id, correlation_id],
            id=workflow_id,
            task_queue=ACTIONS_QUEUE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
    except WorkflowAlreadyStartedError:
        logger.info("high risk workflow exists id=%s", workflow_id)
        return "exists"
    return "started"
