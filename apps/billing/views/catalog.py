"""Public, Lago-backed plan catalog."""

from ninja import Router

from apps.billing.schemas import BillingPlanRead
from apps.billing.services.subscriptions import public_plan_catalog

router = Router(tags=["billing-catalog"], auth=None)


@router.get("/plans", response=list[BillingPlanRead])
async def list_billing_plans(request):
    return await public_plan_catalog()
