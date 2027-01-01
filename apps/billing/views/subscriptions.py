"""Tenant-scoped plan and subscription management."""

from ninja import Router

from apps.billing.schemas import BillingSubscriptionRead, ChangeBillingPlanInput
from apps.billing.services.operations import (
    CancelSubscriptionService,
    ChangePlanService,
    GetSubscriptionService,
    KeepSubscriptionService,
)
from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["billing"], auth=UniversalAuthBearer())


@router.get("/subscription", response=BillingSubscriptionRead)
@require_permission(Permission.BILLING_READ)
async def get_subscription(request):
    """The current plan and any change that is waiting.

    Used by: web Settings > Billing > Plan.
    """

    try:
        return await GetSubscriptionService(
            organisation_id=request.auth.organisation_id
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/subscription/change", response=BillingSubscriptionRead)
@require_permission(Permission.BILLING_MANAGE)
async def post_subscription_change(request, payload: ChangeBillingPlanInput):
    """Move to another plan.

    Used by: web Settings > Billing > Plan.
    """

    try:
        return await ChangePlanService(
            organisation_id=request.auth.organisation_id,
            plan_code=payload.plan_code,
            idempotency_key=payload.idempotency_key,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/subscription/cancel", response=BillingSubscriptionRead)
@require_permission(Permission.BILLING_MANAGE)
async def post_subscription_cancel(request):
    """Cancel the plan.

    Used by: web Settings > Billing > Plan.
    """

    try:
        return await CancelSubscriptionService(
            organisation_id=request.auth.organisation_id
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/subscription/keep", response=BillingSubscriptionRead)
@require_permission(Permission.BILLING_MANAGE)
async def post_subscription_keep(request):
    """Undo a cancellation that hasn't taken effect yet.

    Used by: web Settings > Billing > Plan.
    """

    try:
        return await KeepSubscriptionService(
            organisation_id=request.auth.organisation_id
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc
