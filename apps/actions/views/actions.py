"""Desk and worker routes for high-risk actions."""

from decimal import Decimal
from uuid import UUID

from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.actions.models import ActionRequest
from apps.actions.schemas import SubmitIn
from apps.actions.services.decisions import approve_action, reject_action
from apps.actions.services.ledger import load_request
from apps.actions.services.submit import submit_action
from apps.actions.utils import action_detail, action_summary, require_list_permission
from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["actions"], auth=UniversalAuthBearer())


@router.post("/high-risk", response={200: dict})
@require_permission(Permission.APPROVALS_CREATE)
async def post_high_risk(request, payload: SubmitIn):
    try:
        amount = Decimal(payload.amount)
    except Exception as exc:
        raise HttpError(400, "Amount is not a decimal.") from exc
    try:
        row = await submit_action(
            organisation_id=request.auth.organisation_id,
            interaction_id=payload.interaction_id,
            code=payload.code,
            amount=amount,
            payload=payload.payload,
            user_id=request.auth.user_id,
            initiated_by=payload.initiated_by,
            is_service=bool(request.auth.is_service),
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return await action_detail(row)


@router.get("", response=list[dict])
@paginate(PageEnvelope)
async def list_actions(request):
    require_list_permission(request.auth)
    rows = ActionRequest.objects.filter(
        organisation_id=request.auth.organisation_id
    ).select_related("definition")
    return [action_summary(row) async for row in rows]


@router.get("/{request_id}", response={200: dict})
async def get_action(request, request_id: UUID):
    require_list_permission(request.auth)
    try:
        row = await load_request(
            request_id=request_id,
            organisation_id=request.auth.organisation_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return await action_detail(row)


@router.post("/{request_id}/approve", response={200: dict})
@require_permission(Permission.APPROVALS_DECIDE)
async def post_approve(request, request_id: UUID):
    try:
        return await approve_action(
            request_id=request_id,
            organisation_id=request.auth.organisation_id,
            user_id=request.auth.user_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/{request_id}/reject", response={200: dict})
@require_permission(Permission.APPROVALS_DECIDE)
async def post_reject(request, request_id: UUID):
    try:
        return await reject_action(
            request_id=request_id,
            organisation_id=request.auth.organisation_id,
            user_id=request.auth.user_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
