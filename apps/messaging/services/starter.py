"""Start or signal DigitalAgentWorkflow for an interaction."""

import logging

from django.conf import settings

from apps.common.db import release_db_connection

logger = logging.getLogger(__name__)

WORKFLOWS_QUEUE = "kora.workflows"
WORKFLOW = "DigitalAgentWorkflow"


def digital_workflow_id(interaction_id) -> str:
    return f"digital:{interaction_id}"


async def ensure_digital_agent(
    *,
    interaction_id,
    organisation_id,
    correlation_id: str = "",
    inbound: dict | None = None,
) -> str:
    mode = str(getattr(settings, "TEMPORAL_WORKFLOWS", "temporal") or "temporal")
    if mode != "temporal":
        return "skipped"
    return await _ensure(
        interaction_id=str(interaction_id),
        organisation_id=str(organisation_id),
        correlation_id=correlation_id or "",
        inbound=inbound or {},
    )


async def _ensure(*, interaction_id, organisation_id, correlation_id, inbound) -> str:
    from temporalio.client import Client
    from temporalio.common import WorkflowIDConflictPolicy
    from temporalio.exceptions import WorkflowAlreadyStartedError

    workflow_id = digital_workflow_id(interaction_id)
    await release_db_connection()
    client = await Client.connect(
        settings.TEMPORAL_ADDRESS,
        namespace=settings.TEMPORAL_NAMESPACE,
    )
    try:
        await client.start_workflow(
            WORKFLOW,
            args=[interaction_id, organisation_id, correlation_id, inbound],
            id=workflow_id,
            task_queue=WORKFLOWS_QUEUE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
        return "started"
    except WorkflowAlreadyStartedError:
        logger.info("digital agent exists id=%s", workflow_id)
        if inbound:
            handle = client.get_workflow_handle(workflow_id)
            await handle.signal("message.received", inbound)
        return "signalled"
