"""Signal, query, update, and cancel. The caller organisation is checked first."""

from ninja import Router

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.security import UniversalAuthBearer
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


@router.post("/workflows/{workflow_id}/signal/{name}", response={200: dict})
async def post_signal(request, workflow_id: str, name: str, payload: SignalIn):
    try:
        return await signal_workflow(
            workflow_id=workflow_id,
            name=name,
            organisation_id=organisation_id(request),
            payload=payload.payload,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/workflows/{workflow_id}/update/{name}", response={200: dict})
async def post_update(request, workflow_id: str, name: str, payload: UpdateIn):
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
async def get_query(request, workflow_id: str, name: str):
    try:
        return await query_workflow(
            workflow_id=workflow_id,
            name=name,
            organisation_id=organisation_id(request),
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/workflows/{workflow_id}/cancel", response={200: dict})
async def post_cancel(request, workflow_id: str):
    try:
        return await cancel_workflow(
            workflow_id=workflow_id,
            organisation_id=organisation_id(request),
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
