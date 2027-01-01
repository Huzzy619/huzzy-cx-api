"""Give a customer's message to the conversation's DigitalAgentWorkflow."""

import logging

from django.conf import settings

from apps.common.db import release_db_connection
from apps.common.temporal import connect_temporal

logger = logging.getLogger(__name__)

WORKFLOWS_QUEUE = "kora.workflows"
WORKFLOW = "DigitalAgentWorkflow"
MESSAGE_SIGNAL = "message.received"


def digital_workflow_id(interaction_id) -> str:
    return f"digital:{interaction_id}"


async def ensure_digital_agent(
    *,
    interaction_id,
    organisation_id,
    correlation_id: str = "",
    inbound: dict | None = None,
) -> str:
    """Start the conversation's workflow, or pass the message to the running one.

    Start and signal are one request, so a message can't fall between a workflow
    that is finishing and one that is starting. The workflow ignores a message
    it already has, so calling this twice for the same message is safe.
    """

    mode = str(getattr(settings, "TEMPORAL_WORKFLOWS", "temporal") or "temporal")
    if mode != "temporal":
        return "skipped"

    from temporalio.common import WorkflowIDConflictPolicy

    await release_db_connection()
    client = await connect_temporal()

    signal = (
        {"start_signal": MESSAGE_SIGNAL, "start_signal_args": [inbound]}
        if inbound
        else {}
    )

    await client.start_workflow(
        WORKFLOW,
        args=[str(interaction_id), str(organisation_id), correlation_id or ""],
        id=digital_workflow_id(interaction_id),
        task_queue=WORKFLOWS_QUEUE,
        id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        **signal,
    )

    return "delivered"
