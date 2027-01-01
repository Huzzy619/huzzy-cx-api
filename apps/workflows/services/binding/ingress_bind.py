"""Start a WorkflowRun when a binding resolves to orchestrated mode."""

from uuid import UUID

from asgiref.sync import sync_to_async

from apps.workflows.services.binding.mode import resolve_workflow_bind
from apps.workflows.services.execution.runs import create_run


async def maybe_start_bound_run(
    *,
    organisation_id,
    workflow_definition_id: UUID | None,
    has_simple_agent: bool,
    interaction_id,
    trigger_event: str,
    extra_state: dict | None = None,
):
    """The conversation's run when orchestrated, started if none is open;
    None for simple/unbound."""

    binding = await sync_to_async(resolve_workflow_bind)(
        organisation_id=organisation_id,
        workflow_definition_id=workflow_definition_id,
        has_simple_agent=has_simple_agent,
    )
    if binding.mode != "orchestrated" or not binding.workflow_definition_id:
        return None

    state = {
        "trigger": trigger_event,
        "channel": (extra_state or {}).get("channel") or "",
        **(extra_state or {}),
    }

    return await create_run(
        organisation_id=organisation_id,
        definition_id=binding.workflow_definition_id,
        interaction_id=interaction_id,
        state=state,
        reuse_open=True,
    )
