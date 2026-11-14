"""Signal, query, update, and cancel. The caller organisation is checked first."""

from __future__ import annotations

from ninja import Router, Schema
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.common.security import UniversalAuthBearer
from apps.interactions.services.temporal_bridge import (
    cancel_workflow,
    query_workflow,
    signal_workflow,
    update_workflow,
)

router = Router(
    tags=["temporal-bridge"], auth=UniversalAuthBearer(allow_api_keys=False)
)


class SignalIn(Schema):
    payload: dict = {}


class UpdateIn(Schema):
    text: str = ""


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


def _org(request):
    return request.auth.organisation_id


@router.post("/workflows/{workflow_id}/signal/{name}", response={200: dict})
async def post_signal(request, workflow_id: str, name: str, payload: SignalIn):
    try:
        return await signal_workflow(
            workflow_id=workflow_id,
            name=name,
            organisation_id=_org(request),
            payload=payload.payload,
        )
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/workflows/{workflow_id}/update/{name}", response={200: dict})
async def post_update(request, workflow_id: str, name: str, payload: UpdateIn):
    try:
        return await update_workflow(
            workflow_id=workflow_id,
            name=name,
            organisation_id=_org(request),
            text=payload.text,
        )
    except KoraError as exc:
        raise _http(exc) from exc


@router.get("/workflows/{workflow_id}/query/{name}", response={200: dict})
async def get_query(request, workflow_id: str, name: str):
    try:
        return await query_workflow(
            workflow_id=workflow_id,
            name=name,
            organisation_id=_org(request),
        )
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/workflows/{workflow_id}/cancel", response={200: dict})
async def post_cancel(request, workflow_id: str):
    try:
        return await cancel_workflow(
            workflow_id=workflow_id,
            organisation_id=_org(request),
        )
    except KoraError as exc:
        raise _http(exc) from exc
