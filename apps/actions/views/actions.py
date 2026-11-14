"""Desk and worker routes for high-risk actions."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from ninja import Router, Schema
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.actions.models import ActionRequest
from apps.actions.services.decisions import approve_action, reject_action
from apps.actions.services.ledger import load_request
from apps.actions.services.submit import submit_action
from apps.common.exceptions import KoraError
from apps.common.pagination import PageEnvelope
from apps.common.security import UniversalAuthBearer

router = Router(tags=["actions"], auth=UniversalAuthBearer())


class SubmitIn(Schema):
    interaction_id: UUID
    code: str
    amount: str
    payload: dict = {}
    initiated_by: str = "user"


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


async def _detail(row: ActionRequest) -> dict:
    return {
        "id": str(row.id),
        "status": row.status,
        "amount": str(row.amount),
        "currency": row.currency,
        "required_roles": list((row.policy_snapshot or {}).get("roles") or []),
        "policy_version": (row.policy_snapshot or {}).get("policy_version"),
        "decisions": [
            {
                "approver_id": str(item.approver_id),
                "role": item.role,
                "decision": item.decision,
            }
            async for item in row.decisions.all()
        ],
    }


@router.post("/high-risk", response={200: dict})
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
        raise _http(exc) from exc
    return await _detail(row)


def _summary(row: ActionRequest) -> dict:
    return {
        "id": str(row.id),
        "code": row.definition.code,
        "amount": str(row.amount),
        "currency": row.currency,
        "status": row.status,
        "interaction_id": str(row.interaction_id),
        "created_at": row.created_at,
    }


@router.get("", response=list[dict])
@paginate(PageEnvelope)
async def list_actions(request):
    rows = ActionRequest.objects.filter(
        organisation_id=request.auth.organisation_id
    ).select_related("definition")
    return [_summary(row) async for row in rows]


@router.get("/{request_id}", response={200: dict})
async def get_action(request, request_id: UUID):
    try:
        row = await load_request(
            request_id=request_id,
            organisation_id=request.auth.organisation_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return await _detail(row)


@router.post("/{request_id}/approve", response={200: dict})
async def post_approve(request, request_id: UUID):
    try:
        return await approve_action(
            request_id=request_id,
            organisation_id=request.auth.organisation_id,
            user_id=request.auth.user_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/{request_id}/reject", response={200: dict})
async def post_reject(request, request_id: UUID):
    try:
        return await reject_action(
            request_id=request_id,
            organisation_id=request.auth.organisation_id,
            user_id=request.auth.user_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc
