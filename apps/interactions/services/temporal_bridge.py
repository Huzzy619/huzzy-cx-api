"""Operator bridge. Organisation is checked before any Temporal client call."""

from uuid import UUID

from apps.common.db import release_db_connection
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.temporal import connect_temporal
from apps.interactions.models import Interaction

# Postcall is a fixed enrichment pipeline; signals/updates are not accepted.
POSTCALL_SIGNAL_NAMES: frozenset[str] = frozenset()
POSTCALL_UPDATE_NAMES: frozenset[str] = frozenset()
# Back-compat alias (empty); prefer POSTCALL_SIGNAL_NAMES.
SIGNAL_NAMES = POSTCALL_SIGNAL_NAMES
HRA_SIGNAL_NAMES = frozenset({"approval.granted", "approval.rejected"})
DAG_SIGNAL_NAMES = frozenset(
    {
        "approval.granted",
        "approval.rejected",
        "message.received",
        "agent.session.completed",
    }
)
DIGITAL_SIGNAL_NAMES = frozenset(
    {"message.received", "approval.granted", "approval.rejected"}
)
QUERY_NAME = "status"
HRA_QUERY_NAME = "get_hra_status"
DAG_QUERY_NAME = "get_run_status"
DIGITAL_QUERY_NAME = "get_digital_status"
UPDATE_NAME = "note"


async def _resolve(*, workflow_id: str, organisation_id) -> str:
    """Check that a workflow belongs to this organisation and return its kind.

    Temporal knows nothing about organisations. The id names a record
    (``postcall:``, ``digital:``, ``hra:`` or ``dagrun:``), so that record's owner
    is checked. Every failure says "not found", so ids cannot be probed.
    """

    prefix, _, raw = workflow_id.partition(":")
    if prefix == "postcall" and raw:
        try:
            interaction_id = UUID(raw)
        except ValueError as exc:
            raise NotFoundError("Workflow not found.") from exc

        if not await Interaction.objects.filter(
            pk=interaction_id, organisation_id=organisation_id
        ).aexists():
            raise NotFoundError("Workflow not found.")

        return "postcall"

    if prefix == "digital" and raw:
        try:
            interaction_id = UUID(raw)
        except ValueError as exc:
            raise NotFoundError("Workflow not found.") from exc

        if not await Interaction.objects.filter(
            pk=interaction_id, organisation_id=organisation_id
        ).aexists():
            raise NotFoundError("Workflow not found.")

        return "digital"

    if prefix == "hra" and raw:
        from apps.actions.models import ActionRequest

        try:
            request_id = UUID(raw)
        except ValueError as exc:
            raise NotFoundError("Workflow not found.") from exc

        if not await ActionRequest.objects.filter(
            pk=request_id, organisation_id=organisation_id
        ).aexists():
            raise NotFoundError("Workflow not found.")

        return "hra"

    if prefix == "dagrun" and raw:
        from apps.workflows.models import WorkflowRun

        try:
            run_id = UUID(raw)
        except ValueError as exc:
            raise NotFoundError("Workflow not found.") from exc

        if not await WorkflowRun.objects.filter(
            pk=run_id, organisation_id=organisation_id
        ).aexists():
            raise NotFoundError("Workflow not found.")

        return "dagrun"

    raise NotFoundError("Workflow not found.")


async def _handle(workflow_id: str):

    await release_db_connection()
    client = await connect_temporal()
    return client.get_workflow_handle(workflow_id)


async def signal_workflow(
    *, workflow_id: str, name: str, organisation_id, payload: dict
) -> dict:
    kind = await _resolve(workflow_id=workflow_id, organisation_id=organisation_id)
    if kind == "hra":
        allowed = HRA_SIGNAL_NAMES
    elif kind == "dagrun":
        allowed = DAG_SIGNAL_NAMES
    elif kind == "digital":
        allowed = DIGITAL_SIGNAL_NAMES
    else:
        allowed = POSTCALL_SIGNAL_NAMES

    if name not in allowed:
        raise ValidationError("Signal is not allowed.")

    handle = await _handle(workflow_id)
    await handle.signal(name, payload)

    return {"workflow_id": workflow_id, "signalled": name}


async def query_workflow(*, workflow_id: str, name: str, organisation_id) -> dict:
    kind = await _resolve(workflow_id=workflow_id, organisation_id=organisation_id)
    if kind == "hra":
        expected = HRA_QUERY_NAME
    elif kind == "dagrun":
        expected = DAG_QUERY_NAME
    elif kind == "digital":
        expected = DIGITAL_QUERY_NAME
    else:
        expected = QUERY_NAME

    if name != expected:
        raise ValidationError("Query is not allowed.")

    handle = await _handle(workflow_id)
    value = await handle.query(name)

    return {"workflow_id": workflow_id, "status": value}


async def update_workflow(
    *, workflow_id: str, name: str, organisation_id, text: str
) -> dict:
    kind = await _resolve(workflow_id=workflow_id, organisation_id=organisation_id)
    if kind != "postcall" or name not in POSTCALL_UPDATE_NAMES:
        raise ValidationError("Update is not allowed.")

    handle = await _handle(workflow_id)
    value = await handle.execute_update(name, text)

    return {"workflow_id": workflow_id, "result": value}


async def cancel_workflow(*, workflow_id: str, organisation_id) -> dict:
    kind = await _resolve(workflow_id=workflow_id, organisation_id=organisation_id)
    if kind != "postcall":
        raise NotFoundError("Workflow not found.")

    handle = await _handle(workflow_id)
    await handle.cancel()

    return {"workflow_id": workflow_id, "cancelled": True}
