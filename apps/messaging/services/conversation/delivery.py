"""Hand a customer's message to whatever answers the conversation."""

import logging

from asgiref.sync import sync_to_async

from apps.common.db import release_db_connection
from apps.common.temporal import connect_temporal
from apps.interactions.models import Interaction
from apps.messaging.models import Message, MessagingChannel
from apps.messaging.services.conversation.starter import (
    MESSAGE_SIGNAL,
    ensure_digital_agent,
)
from apps.messaging.services.text_agent import people
from apps.workflows.models import WorkflowRun
from apps.workflows.services.binding.ingress_bind import maybe_start_bound_run
from apps.workflows.services.binding.mode import resolve_workflow_bind

logger = logging.getLogger(__name__)

_GOING = [WorkflowRun.Status.PENDING, WorkflowRun.Status.RUNNING]


async def deliver_message(
    *, channel: MessagingChannel, interaction: Interaction, message: Message
) -> None:
    """Safe to repeat: both workflows ignore a message they already have."""

    inbound = {
        "message_id": str(message.pk),
        "body": message.body,
        "customer_key": interaction.customer_ref,
    }

    binding = await sync_to_async(resolve_workflow_bind)(
        organisation_id=channel.organisation_id,
        workflow_definition_id=channel.workflow_definition_id,
        has_simple_agent=True,
    )
    if binding.mode == "orchestrated" and not await _to_workflow(
        channel=channel, interaction=interaction, inbound=inbound
    ):
        return

    await ensure_digital_agent(
        interaction_id=interaction.pk,
        organisation_id=channel.organisation_id,
        correlation_id=str(interaction.correlation_id),
        inbound=inbound,
    )


async def _to_workflow(
    *, channel: MessagingChannel, interaction: Interaction, inbound: dict
) -> bool:
    """Give the message to the channel's workflow. True when its agent step has
    the conversation, so the agent should get the message too."""

    run = await WorkflowRun.objects.filter(
        organisation_id=channel.organisation_id,
        status__in=_GOING,
        state_json__interaction_id=str(interaction.pk),
    ).afirst()
    if run is None:
        if await people.who_has(interaction.pk) != people.AI:
            return False  # a person is answering; don't start the workflow again

        await maybe_start_bound_run(
            organisation_id=channel.organisation_id,
            workflow_definition_id=channel.workflow_definition_id,
            has_simple_agent=True,
            interaction_id=interaction.pk,
            trigger_event="inbound.message",
            extra_state={"channel": "digital", **inbound},
        )
        return False

    awaiting = (run.state_json or {}).get("awaiting_agent") or {}
    if awaiting.get("channel") == "digital":
        return True

    await _signal(run, inbound)
    return False


async def _signal(run: WorkflowRun, inbound: dict) -> None:
    from temporalio.service import RPCError, RPCStatusCode

    await release_db_connection()
    client = await connect_temporal()

    try:
        await client.get_workflow_handle(run.temporal_workflow_id).signal(
            MESSAGE_SIGNAL, inbound
        )
    except RPCError as exc:
        # Not started yet: the outbox tries again. Otherwise it has just finished.
        if (
            exc.status != RPCStatusCode.NOT_FOUND
            or run.status == WorkflowRun.Status.PENDING
        ):
            raise

        logger.info("workflow run already finished run=%s", run.pk)
