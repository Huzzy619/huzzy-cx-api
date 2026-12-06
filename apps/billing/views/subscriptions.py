"""Tenant-scoped plan and subscription management."""

from ninja import Router
from ninja.errors import HttpError

from apps.billing.cache import billing_read_cache
from apps.billing.schemas import BillingSubscriptionRead, ChangeBillingPlanInput
from apps.billing.services.subscriptions import (
    cancel_subscription,
    change_plan,
    keep_subscription,
    subscription_snapshot,
)
from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.organisations.models import Organisation

router = Router(tags=["billing"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


async def _organisation(request) -> Organisation:
    return await Organisation.objects.aget(pk=request.auth.organisation_id)


@router.get("/subscription", response=BillingSubscriptionRead)
@require_permission(Permission.BILLING_READ)
async def get_subscription(request):
    async def build() -> dict:
        return await subscription_snapshot(organisation=await _organisation(request))

    try:
        return await billing_read_cache.aget_or_build(
            build, "subscription", scope_id=request.auth.organisation_id
        )
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/subscription/change", response=BillingSubscriptionRead)
@require_permission(Permission.BILLING_MANAGE)
async def post_subscription_change(request, payload: ChangeBillingPlanInput):
    try:
        return await change_plan(
            organisation=await _organisation(request),
            plan_code=payload.plan_code,
            idempotency_key=payload.idempotency_key,
        )
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/subscription/cancel", response=BillingSubscriptionRead)
@require_permission(Permission.BILLING_MANAGE)
async def post_subscription_cancel(request):
    try:
        return await cancel_subscription(
            organisation=await _organisation(request),
        )
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/subscription/keep", response=BillingSubscriptionRead)
@require_permission(Permission.BILLING_MANAGE)
async def post_subscription_keep(request):
    try:
        return await keep_subscription(
            organisation=await _organisation(request),
        )
    except KoraError as exc:
        raise _http(exc) from exc
