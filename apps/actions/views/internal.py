"""Temporal worker entry points. The ledger call stays in Django."""

from ninja import Router

from apps.actions.schemas import ActionIn
from apps.actions.services.ledger import (
    execute_action,
    open_approvals,
    reconcile_action,
    reject_request,
    validate_request,
)
from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.org_path import require_body_matches_path
from apps.interactions.permissions import TemporalWorkerAuth

router = Router(tags=["actions-internal"], auth=TemporalWorkerAuth())


@router.post("/validate", response={200: dict})
async def post_validate(request, payload: ActionIn):
    require_body_matches_path(request, payload.organisation_id)
    try:
        return await validate_request(
            request_id=payload.request_id,
            organisation_id=payload.organisation_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/open", response={200: dict})
async def post_open(request, payload: ActionIn):
    require_body_matches_path(request, payload.organisation_id)
    try:
        return await open_approvals(
            request_id=payload.request_id,
            organisation_id=payload.organisation_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/execute", response={200: dict})
async def post_execute(request, payload: ActionIn):
    require_body_matches_path(request, payload.organisation_id)
    try:
        return await execute_action(
            request_id=payload.request_id,
            organisation_id=payload.organisation_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/reconcile", response={200: dict})
async def post_reconcile(request, payload: ActionIn):
    require_body_matches_path(request, payload.organisation_id)
    try:
        return await reconcile_action(
            request_id=payload.request_id,
            organisation_id=payload.organisation_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/reject", response={200: dict})
async def post_reject(request, payload: ActionIn):
    require_body_matches_path(request, payload.organisation_id)
    try:
        return await reject_request(
            request_id=payload.request_id,
            organisation_id=payload.organisation_id,
            reason=payload.reason or "signal",
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
