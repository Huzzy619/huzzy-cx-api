"""Start PostCallEnrichmentWorkflow from the outbox consumer.

This module is not imported by domain transactions. Duplicate deliveries use
the same workflow id and are success.
"""

import logging

from django.conf import settings

from apps.common.db import release_db_connection

logger = logging.getLogger(__name__)

AI_QUEUE = "kora.ai"
WORKFLOW = "PostCallEnrichmentWorkflow"


def postcall_workflow_id(interaction_id) -> str:
    return f"postcall:{interaction_id}"


async def start_postcall_workflow(
    *, interaction_id, organisation_id, correlation_id: str
) -> str:
    mode = str(getattr(settings, "TEMPORAL_POSTCALL", "off") or "off")
    if mode not in {"dual", "temporal"}:
        return "skipped"
    return await _start(
        interaction_id=str(interaction_id),
        organisation_id=str(organisation_id),
        correlation_id=correlation_id or "",
    )


async def _start(
    *, interaction_id: str, organisation_id: str, correlation_id: str
) -> str:
    from temporalio.client import Client
    from temporalio.common import (
        SearchAttributeKey,
        SearchAttributePair,
        TypedSearchAttributes,
        WorkflowIDConflictPolicy,
    )
    from temporalio.exceptions import WorkflowAlreadyStartedError

    workflow_id = postcall_workflow_id(interaction_id)
    await release_db_connection()
    client = await Client.connect(
        settings.TEMPORAL_ADDRESS,
        namespace=settings.TEMPORAL_NAMESPACE,
    )
    try:
        await client.start_workflow(
            WORKFLOW,
            args=[interaction_id, correlation_id, organisation_id],
            id=workflow_id,
            task_queue=AI_QUEUE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
            memo={
                "OrganisationId": organisation_id,
                "InteractionId": interaction_id,
                "CorrelationId": correlation_id,
                "WorkflowKind": "post_call",
            },
            search_attributes=TypedSearchAttributes(
                [
                    SearchAttributePair(
                        SearchAttributeKey.for_keyword("OrganisationId"),
                        organisation_id,
                    ),
                    SearchAttributePair(
                        SearchAttributeKey.for_keyword("InteractionId"),
                        interaction_id,
                    ),
                    SearchAttributePair(
                        SearchAttributeKey.for_keyword("CorrelationId"),
                        correlation_id,
                    ),
                    SearchAttributePair(
                        SearchAttributeKey.for_keyword("WorkflowKind"),
                        "post_call",
                    ),
                ]
            ),
        )
    except WorkflowAlreadyStartedError:
        logger.info("postcall workflow already started id=%s", workflow_id)
        return "exists"
    logger.info(
        "postcall workflow started id=%s correlation=%s",
        workflow_id,
        correlation_id,
    )
    return "started"
