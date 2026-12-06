"""Application-side enforcement for plan entitlements."""

from apps.billing.models import BillingCustomerLink
from apps.billing.plan_catalog import LEGACY_PLAN, plan_for_code
from apps.common.exceptions import PermissionDeniedError


def plan_allows(*, plan_code: str | None, entitlement: str) -> bool:
    return bool(plan_for_code(plan_code).entitlements.get(entitlement, False))


def seat_limit_for_plan(*, plan_code: str | None) -> int | None:
    return plan_for_code(plan_code).max_seats


async def plan_code_for_organisation(*, organisation_id) -> str:
    from apps.billing.cache import plan_code_cache

    async def from_database() -> str:
        return (
            await BillingCustomerLink.objects.filter(organisation_id=organisation_id)
            .values_list("plan_code", flat=True)
            .afirst()
        ) or LEGACY_PLAN.code

    return await plan_code_cache.aget_or_build(from_database, scope_id=organisation_id)


async def require_plan_entitlement(*, organisation_id, entitlement: str) -> None:
    plan_code = await plan_code_for_organisation(organisation_id=organisation_id)
    if not plan_allows(plan_code=plan_code, entitlement=entitlement):
        raise PermissionDeniedError(
            "This feature is not included in the current plan.",
            entitlement=entitlement,
            plan_code=plan_code,
        )
