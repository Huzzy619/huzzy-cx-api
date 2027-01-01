"""Desk and worker routes for high-risk actions.

Approve and reject from the Kora phone app need a step-up token in
``X-Kora-Step-Up`` (M10, MOB-BE-14); the web console decides as before.
"""

from uuid import UUID

from ninja import Body, Router
from ninja.pagination import paginate

from apps.actions.schemas import (
    ApprovalDetailOut,
    ApprovalFilter,
    ApprovalSummaryOut,
    DecideIn,
    DecisionResultOut,
    SubmitIn,
)
from apps.actions.services.approvals import (
    DecideActionService,
    GetActionService,
    ListActionsService,
    SubmitHighRiskActionService,
)
from apps.actions.utils import Viewer, decision_client, require_list_permission
from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["actions"], auth=UniversalAuthBearer())


@router.post("/high-risk", response={200: ApprovalDetailOut})
@require_permission(Permission.APPROVALS_CREATE)
async def post_high_risk(request, payload: SubmitIn):
    """Ask for a high-risk action, such as a refund, which waits until people approve
    it.

    Used by: no app screen. AI agents and Ask Kora raise theirs through the same
    service.
    """

    try:
        return await SubmitHighRiskActionService(
            organisation_id=request.auth.organisation_id,
            user_id=request.auth.user_id,
            is_service=bool(request.auth.is_service),
            viewer=Viewer.of(request.auth),
            payload=payload,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.get("", response=list[ApprovalSummaryOut])
@paginate(PageEnvelope)
async def list_actions(request, status: ApprovalFilter = "all"):
    """Newest first. ``pending`` is what still waits; ``decided`` is the rest.

    Used by: web Approvals (/app/supervisor/approvals); mobile Approvals.
    """

    require_list_permission(request.auth)
    return await ListActionsService(
        organisation_id=request.auth.organisation_id,
        status=status,
        viewer=Viewer.of(request.auth),
    ).process()


@router.get("/{request_id}", response={200: ApprovalDetailOut})
async def get_action(request, request_id: UUID):
    """One request: what was asked for, why, and who has decided.

    Used by: web approval page (/app/supervisor/approvals/[id]); mobile approval
    page.
    """

    require_list_permission(request.auth)
    try:
        return await GetActionService(
            organisation_id=request.auth.organisation_id,
            request_id=request_id,
            viewer=Viewer.of(request.auth),
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/{request_id}/approve", response={200: DecisionResultOut})
@require_permission(Permission.APPROVALS_DECIDE)
async def post_approve(
    request, request_id: UUID, payload: Body[DecideIn | None] = None
):
    """Approve a high-risk action.

    It runs once enough people have approved, and never on the say-so of the person
    who asked.

    Used by: web approval page; mobile approval page, with a step-up token.
    """

    return await DecideActionService(
        decision="approve",
        request_id=request_id,
        client=decision_client(request),
        body=payload or DecideIn(),
    ).process()


@router.post("/{request_id}/reject", response={200: DecisionResultOut})
@require_permission(Permission.APPROVALS_DECIDE)
async def post_reject(request, request_id: UUID, payload: Body[DecideIn | None] = None):
    """Reject a high-risk action, so it never runs.

    Used by: web approval page; mobile approval page and the push notification.
    """

    return await DecideActionService(
        decision="reject",
        request_id=request_id,
        client=decision_client(request),
        body=payload or DecideIn(),
    ).process()
