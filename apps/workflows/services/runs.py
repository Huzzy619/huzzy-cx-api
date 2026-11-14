"""Open a run on the published version and match trigger bindings."""

from __future__ import annotations

import logging
import uuid

from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.outbox import write_outbox_event
from apps.interactions.models import Interaction
from apps.workflows.models import (
    WorkflowDefinition,
    WorkflowDefinitionVersion,
    WorkflowRun,
)
from apps.workflows.services.expressions import ExprError, evaluate
from apps.workflows.services.publish import load_definition

logger = logging.getLogger(__name__)


@atomic_core
def create_run(
    *,
    organisation_id,
    definition_id,
    state: dict | None = None,
    interaction_id=None,
    correlation_id=None,
) -> WorkflowRun:
    state = dict(state or {})
    definition = (
        WorkflowDefinition.objects.select_for_update()
        .filter(pk=definition_id, organisation_id=organisation_id)
        .first()
    )
    if definition is None:
        raise NotFoundError("Workflow not found.")
    version = (
        WorkflowDefinitionVersion.objects.filter(
            pk=definition.active_version_id
        ).first()
        if definition.active_version_id
        else None
    )
    if version is None:
        raise ValidationError("Publish the workflow before starting a run.")
    if interaction_id:
        interaction = Interaction.objects.filter(
            pk=interaction_id,
            organisation_id=organisation_id,
        ).first()
        if interaction is None:
            raise NotFoundError("Interaction not found.")
        state["interaction_id"] = str(interaction.id)
        correlation_id = correlation_id or interaction.correlation_id
    run = WorkflowRun.objects.create(
        organisation_id=organisation_id,
        definition=definition,
        dag_version=version,
        temporal_workflow_id="pending",
        status=WorkflowRun.Status.PENDING,
        state_json=state,
        snapshot={"node_id": None, "phase": "pending"},
        correlation_id=correlation_id or uuid.uuid4(),
    )
    run.temporal_workflow_id = f"dagrun:{run.id}"
    run.save(update_fields=["temporal_workflow_id"])
    write_outbox_event(
        organisation=definition.organisation,
        aggregate_type="workflow_run",
        aggregate_id=run.id,
        event_type="workflow_run.requested",
        payload={
            "run_id": str(run.id),
            "definition_id": str(definition.id),
            "version_id": str(version.id),
        },
        correlation_id=run.correlation_id,
    )
    return run


async def list_runs(*, organisation_id, definition_id) -> list[WorkflowRun]:
    await load_definition(organisation_id=organisation_id, definition_id=definition_id)
    return [
        row
        async for row in WorkflowRun.objects.filter(
            organisation_id=organisation_id,
            definition_id=definition_id,
        )
        .select_related("dag_version")
        .order_by("-created_at")
    ]


async def load_run(*, organisation_id, run_id) -> WorkflowRun:
    row = await (
        WorkflowRun.objects.filter(pk=run_id, organisation_id=organisation_id)
        .select_related("dag_version", "definition")
        .prefetch_related("nodes")
        .afirst()
    )
    if row is None:
        raise NotFoundError("Workflow run not found.")
    return row


async def start_bound_runs(envelope: dict) -> int:
    event_type = envelope.get("event_type") or ""
    if event_type == "workflow_run.requested":
        return 0
    organisation_id = envelope.get("organisation_id")
    if not organisation_id:
        return 0
    from apps.workflows.models import WorkflowTriggerBinding

    bindings = WorkflowTriggerBinding.objects.filter(
        organisation_id=organisation_id,
        event_type=event_type,
        definition__status=WorkflowDefinition.Status.ACTIVE,
    ).select_related("definition")
    started = 0
    raw = envelope.get("payload")
    payload = raw if isinstance(raw, dict) else {}
    async for binding in bindings:
        if binding.filter_expr and not _matches(binding.filter_expr, payload):
            continue
        state = {"event": payload}
        if envelope.get("aggregate_type") == "interaction":
            state["interaction_id"] = str(envelope.get("aggregate_id") or "")
        try:
            correlation = envelope.get("correlation_id") or None
            await create_run(
                organisation_id=organisation_id,
                definition_id=binding.definition_id,
                state=state,
                correlation_id=correlation,
            )
        except NotFoundError, ValidationError:
            logger.exception(
                "workflow trigger skipped definition=%s", binding.definition_id
            )
            continue
        started += 1
    return started


def _matches(expression: str, payload: dict) -> bool:
    try:
        return evaluate(expression, {**(payload or {}), "node": {}})
    except ExprError:
        logger.error("workflow trigger filter rejected")
        return False
