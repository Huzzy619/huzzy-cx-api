"""Kora's self-serve plan catalog and application-enforced entitlements."""

from dataclasses import dataclass

from django.conf import settings


@dataclass(frozen=True)
class PlanSpec:
    code: str
    tier: str
    name: str
    interval: str
    interval_months: int
    workspace_amount_cents: int
    seat_amount_cents: int
    rank: int
    max_seats: int | None
    entitlements: dict[str, bool | int]
    features: tuple[str, ...]

    @property
    def monthly_workspace_amount_cents(self) -> int:
        return self.workspace_amount_cents // self.interval_months


_COMMON_FEATURES = {
    "standard_workflows": True,
    "whatsapp_messaging": True,
    # Developer API keys and webhooks are available on every plan, including Free.
    "developer_api": True,
    "webhooks": True,
}

_TIERS = (
    {
        "tier": "starter",
        "name": "Starter",
        "rank": 1,
        "monthly_workspace": 45_000,
        "annual_workspace_monthly": 38_000,
        "max_seats": 10,
        "entitlements": {
            **_COMMON_FEATURES,
            "all_channels": False,
        },
        "features": (
            "Up to 10 active seats",
            "Standard workflows",
            "WhatsApp messaging",
            "Developer API and webhooks",
        ),
    },
    {
        "tier": "business",
        "name": "Business",
        "rank": 2,
        "monthly_workspace": 78_000,
        "annual_workspace_monthly": 66_000,
        "max_seats": 50,
        "entitlements": {
            **_COMMON_FEATURES,
            "all_channels": True,
        },
        "features": (
            "Up to 50 active seats",
            "WhatsApp and custom web chat channels",
            "Standard workflows",
            "Developer API and webhooks",
        ),
    },
    {
        "tier": "enterprise",
        "name": "Enterprise",
        "rank": 3,
        "monthly_workspace": 120_000,
        "annual_workspace_monthly": 102_000,
        "max_seats": None,
        "entitlements": {
            **_COMMON_FEATURES,
            "all_channels": True,
        },
        "features": (
            "WhatsApp and custom web chat channels",
            "Standard workflows",
            "Developer API and webhooks",
            "Custom commercial terms",
        ),
    },
)


def _make_plan(tier: dict, interval: str) -> PlanSpec:
    if interval == "monthly":
        workspace_monthly = tier["monthly_workspace"]
        seat_monthly = 38_000
        interval_months = 1
    else:
        workspace_monthly = tier["annual_workspace_monthly"]
        seat_monthly = 32_000
        interval_months = 12

    return PlanSpec(
        code=f"kora_{tier['tier']}_{interval}",
        tier=tier["tier"],
        name=tier["name"],
        interval=interval,
        interval_months=interval_months,
        workspace_amount_cents=workspace_monthly * 100 * interval_months,
        seat_amount_cents=seat_monthly * 100,
        rank=tier["rank"],
        max_seats=tier["max_seats"],
        entitlements=dict(tier["entitlements"]),
        features=(
            *tier["features"],
            f"{settings.AI_MESSAGING_MONTHLY_CREDITS[tier['tier']]:,} AI messaging "
            "credits a month",
        ),
    )


PLAN_CATALOG = tuple(
    _make_plan(tier, interval) for tier in _TIERS for interval in ("monthly", "yearly")
)
PLAN_BY_CODE = {plan.code: plan for plan in PLAN_CATALOG}

LEGACY_PLAN = PlanSpec(
    code="kora_default",
    tier="free",
    name="Free workspace",
    interval="monthly",
    interval_months=1,
    workspace_amount_cents=0,
    seat_amount_cents=0,
    rank=0,
    max_seats=1,
    entitlements={
        "standard_workflows": True,
        "whatsapp_messaging": False,
        "developer_api": True,
        "webhooks": True,
        "all_channels": False,
    },
    features=(
        "One owner seat",
        "Developer API keys and webhooks",
        "Choose a paid plan to add seats and channels",
    ),
)


def plan_for_code(code: str | None) -> PlanSpec:
    return PLAN_BY_CODE.get(code or "", LEGACY_PLAN)


def lago_entitlements(plan: PlanSpec) -> dict[str, dict[str, bool | int]]:
    return {
        "kora_workspace": {
            "max_seats": plan.max_seats if plan.max_seats is not None else 1_000_000,
        },
        "kora_capabilities": {
            "standard_workflows": plan.entitlements["standard_workflows"],
            "whatsapp_messaging": plan.entitlements["whatsapp_messaging"],
            "all_channels": plan.entitlements["all_channels"],
        },
        "kora_developer": {
            "api_keys": plan.entitlements["developer_api"],
            "webhooks": plan.entitlements["webhooks"],
        },
    }


def included_ai_messaging_credits(plan_code: str | None) -> int:
    """AI messaging credits the plan includes each month, before any are charged."""

    return int(
        settings.AI_MESSAGING_MONTHLY_CREDITS.get(plan_for_code(plan_code).tier, 0)
    )
