"""Open a run on the published version and match trigger bindings."""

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
    reuse_open: bool = False,
) -> WorkflowRun:
    """Start a run. ``reuse_open`` returns the one already going for the
    conversation instead, so a second message doesn't start the workflow again."""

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

        # The lock on the definition keeps two messages from both starting one.
        going = (
            reuse_open
            and WorkflowRun.objects.filter(
                organisation_id=organisation_id,
                definition=definition,
                status__in=[WorkflowRun.Status.PENDING, WorkflowRun.Status.RUNNING],
                state_json__interaction_id=str(interaction.id),
            ).first()
        )
        if going:
            return going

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
    """Start every active workflow that is triggered by this event.

    The event that announces a run is ignored, or a run could start itself. One
    broken workflow is logged and does not stop the others.
    """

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

        state: dict[str, object] = {"event": payload}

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


def _step_state(status: str, *, waiting: bool) -> str:
    if status == "failed":
        return "failed"
    if status == "succeeded":
        return "succeeded"

    return "waiting" if waiting else "active"


async def run_path(*, organisation_id, definition_id, run_id) -> dict:
    """The actual path of one run, on the graph of the version it ran (DAG-61)."""

    run = await (
        WorkflowRun.objects.filter(
            pk=run_id,
            organisation_id=organisation_id,
            definition_id=definition_id,
        )
        .select_related("dag_version")
        .afirst()
    )
    if run is None:
        raise NotFoundError("Workflow run not found.")

    snapshot = run.snapshot or {}
    current = snapshot.get("node_id")
    phase = str(snapshot.get("phase") or run.status)
    waiting = phase.startswith("waiting")
    rows = [row async for row in run.nodes.all().order_by("started_at", "created_at")]
    steps = []
    for row in rows:
        output = row.output_summary or {}
        steps.append(
            {
                "node_id": row.node_id,
                "status": row.status,
                "state": _step_state(
                    row.status, waiting=waiting and row.node_id == current
                ),
                "started_at": row.started_at.isoformat() if row.started_at else None,
                "finished_at": (
                    row.finished_at.isoformat() if row.finished_at else None
                ),
                "error": row.error,
                "exit_reason": str(output.get("exit_reason") or ""),
            }
        )

    if current and current not in {step["node_id"] for step in steps}:
        steps.append(
            {
                "node_id": current,
                "status": run.status,
                "state": "failed"
                if run.status == WorkflowRun.Status.FAILED
                else ("waiting" if waiting else "active"),
                "started_at": None,
                "finished_at": None,
                "error": "",
                "exit_reason": "",
            }
        )

    state = run.state_json or {}
    return {
        "id": str(run.id),
        "definition_id": str(run.definition_id),
        "status": run.status,
        "phase": phase,
        "node_id": current,
        "version": run.dag_version.version_int,
        "document": run.dag_version.dag_json or {},
        "steps": steps,
        "interaction_id": str(state.get("interaction_id") or "") or None,
        "created_at": run.created_at.isoformat(),
        "updated_at": run.updated_at.isoformat(),
    }
