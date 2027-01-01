"""Signal, query, update, and cancel. The caller organisation is checked first."""

from ninja import Router

from apps.common.exceptions import KoraError, PermissionDeniedError
from apps.common.http import kora_http
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.interactions.schemas import SignalIn, UpdateIn
from apps.interactions.services.temporal_bridge import (
    cancel_workflow,
    query_workflow,
    signal_workflow,
    update_workflow,
)
from apps.interactions.utils import organisation_id

router = Router(
    tags=["temporal-bridge"], auth=UniversalAuthBearer(allow_api_keys=False)
)


def _refuse_approval_signal(name: str) -> None:
    """Approval outcomes can't be injected over HTTP.

    This route only checks for a workflow permission, so an `approval.*` signal
    here would skip the role, separation-of-duties and quorum rules. Decisions
    go through `/actions/{id}/approve|reject`, which enforces them and then
    signals the workflow in-process.
    """

    if name.startswith("approval."):
        raise PermissionDeniedError(
            "Approval decisions are made through /actions/{id}/approve or /reject."
        )


@router.post("/workflows/{workflow_id}/signal/{name}", response={200: dict})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def post_signal(request, workflow_id: str, name: str, payload: SignalIn):
    """Send a signal to one of the organisation's running workflows.

    Approval signals are refused, because decisions must go through the approvals
    routes.

    Used by: our operators, for repairing a stuck workflow; no app screen.
    """

    try:
        _refuse_approval_signal(name)
        return await signal_workflow(
            workflow_id=workflow_id,
            name=name,
            organisation_id=organisation_id(request),
            payload=payload.payload,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/workflows/{workflow_id}/update/{name}", response={200: dict})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def post_update(request, workflow_id: str, name: str, payload: UpdateIn):
    """Send an update to a running workflow and wait for its answer.

    Used by: our operators; no app screen.
    """

    try:
        return await update_workflow(
            workflow_id=workflow_id,
            name=name,
            organisation_id=organisation_id(request),
            text=payload.text,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.get("/workflows/{workflow_id}/query/{name}", response={200: dict})
@require_permission(Permission.WORKFLOWS_READ)
async def get_query(request, workflow_id: str, name: str):
    """Read the state of a running workflow without changing it.

    Used by: our operators; no app screen.
    """

    try:
        return await query_workflow(
            workflow_id=workflow_id,
            name=name,
            organisation_id=organisation_id(request),
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/workflows/{workflow_id}/cancel", response={200: dict})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def post_cancel(request, workflow_id: str):
    """Ask a running workflow to stop.

    Used by: our operators; no app screen.
    """

    try:
        return await cancel_workflow(
            workflow_id=workflow_id,
            organisation_id=organisation_id(request),
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
