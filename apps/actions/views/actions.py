"""Desk and worker routes for high-risk actions.

Approve and reject from the Kora phone app need a step-up token in
``X-Kora-Step-Up`` (M10, MOB-BE-14); the web console decides as before.
"""

from decimal import Decimal
from uuid import UUID

from ninja import Body, Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.actions.models import ActionRequest, ApprovalDecision
from apps.actions.schemas import (
    ApprovalDetailOut,
    ApprovalFilter,
    ApprovalSummaryOut,
    DecideIn,
    DecisionResultOut,
    SubmitIn,
)
from apps.actions.services.decisions import (
    DecisionAudit,
    approve_action,
    reject_action,
)
from apps.actions.services.ledger import load_request
from apps.actions.services.submit import submit_action
from apps.actions.utils import (
    Viewer,
    action_detail,
    action_summary,
    require_list_permission,
)
from apps.common.client import client_for
from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.identity.services.step_up import use_step_up

router = Router(tags=["actions"], auth=UniversalAuthBearer())

STEP_UP_HEADER = "X-Kora-Step-Up"
DECIDED = (
    ActionRequest.Status.APPROVED,
    ActionRequest.Status.EXECUTING,
    ActionRequest.Status.SUCCEEDED,
    ActionRequest.Status.FAILED,
    ActionRequest.Status.UNKNOWN,
    ActionRequest.Status.REJECTED,
)


@router.post("/high-risk", response={200: ApprovalDetailOut})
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
        row = await load_request(
            request_id=row.id, organisation_id=request.auth.organisation_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return await action_detail(row, Viewer.of(request.auth))


@router.get("", response=list[ApprovalSummaryOut])
@paginate(PageEnvelope)
async def list_actions(request, status: ApprovalFilter = "all"):
    """Newest first. ``pending`` is what still waits; ``decided`` is the rest."""

    require_list_permission(request.auth)
    rows = ActionRequest.objects.filter(
        organisation_id=request.auth.organisation_id
    ).select_related("definition", "interaction", "interaction__customer")
    if status == "pending":
        rows = rows.filter(status=ActionRequest.Status.PENDING_APPROVAL)
    elif status == "decided":
        rows = rows.filter(status__in=DECIDED)
    viewer = Viewer.of(request.auth)
    return [
        await action_summary(row, viewer) async for row in rows.order_by("-created_at")
    ]


@router.get("/{request_id}", response={200: ApprovalDetailOut})
async def get_action(request, request_id: UUID):
    require_list_permission(request.auth)
    try:
        row = await load_request(
            request_id=request_id,
            organisation_id=request.auth.organisation_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return await action_detail(row, Viewer.of(request.auth))


@router.post("/{request_id}/approve", response={200: DecisionResultOut})
@require_permission(Permission.APPROVALS_DECIDE)
async def post_approve(
    request, request_id: UUID, payload: Body[DecideIn | None] = None
):
    # Outside the try: a step-up refusal keeps its code for the app.
    audit = await _audit(request, "approve", payload or DecideIn())
    try:
        return await approve_action(
            request_id=request_id,
            organisation_id=request.auth.organisation_id,
            user_id=request.auth.user_id,
            audit=audit,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/{request_id}/reject", response={200: DecisionResultOut})
@require_permission(Permission.APPROVALS_DECIDE)
async def post_reject(request, request_id: UUID, payload: Body[DecideIn | None] = None):
    # Outside the try: a step-up refusal keeps its code for the app.
    audit = await _audit(request, "reject", payload or DecideIn())
    try:
        return await reject_action(
            request_id=request_id,
            organisation_id=request.auth.organisation_id,
            user_id=request.auth.user_id,
            audit=audit,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


async def _audit(request, decision: str, body: DecideIn) -> DecisionAudit:
    """The web decides as before. The phone must spend a step-up token."""

    reason = body.reason.strip()
    if not client_for(request).is_mobile:
        return DecisionAudit(reason=reason)
    step_up = await use_step_up(
        request.headers.get(STEP_UP_HEADER),
        user_id=request.auth.user_id,
        organisation_id=request.auth.organisation_id,
        device_session_id=request.auth.device_session_id,
        decision=decision,
    )
    channel = (
        ApprovalDecision.Channel.NOTIFICATION
        if body.from_notification
        else ApprovalDecision.Channel.APP
    )
    return DecisionAudit(
        channel=channel,
        step_up_method=step_up.method,
        device_session_id=step_up.device_session_id,
        reason=reason,
    )
