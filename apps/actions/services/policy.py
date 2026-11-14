"""Default NGN tiers. At or under 10000 needs a supervisor. Above that, finance too."""

from __future__ import annotations

from decimal import Decimal

from apps.actions.models import HighRiskActionDefinition

DEFAULT_TIERS = [
    {"max_amount": "10000.00", "roles": ["supervisor"]},
    {"max_amount": None, "roles": ["supervisor", "finance"]},
]
DEFAULT_MAXIMUM = Decimal("500000.00")


def roles_for_amount(tiers: list, amount: Decimal) -> list[str]:
    bounded: list[tuple[Decimal, list[str]]] = []
    open_roles = ["supervisor", "finance"]
    for tier in tiers or []:
        roles = list(tier.get("roles") or [])
        raw = tier.get("max_amount")
        if raw in (None, ""):
            open_roles = roles
            continue
        bounded.append((Decimal(str(raw)), roles))
    bounded.sort(key=lambda item: item[0])
    for limit, roles in bounded:
        if amount <= limit:
            return roles
    return open_roles


def snapshot_for(definition: HighRiskActionDefinition, amount: Decimal) -> dict:
    roles = roles_for_amount(definition.tiers, amount)
    return {
        "policy_version": definition.policy_version,
        "roles": roles,
        "tiers": definition.tiers,
        "sla_hours": definition.approval_sla_hours,
        "maximum_amount": str(definition.maximum_amount),
    }


def ensure_refund_definition(organisation) -> HighRiskActionDefinition:
    row, _created = HighRiskActionDefinition.objects.get_or_create(
        organisation=organisation,
        code="refund",
        defaults={
            "input_schema": {"type": "object"},
            "currency": "NGN",
            "policy_version": 1,
            "tiers": DEFAULT_TIERS,
            "maximum_amount": DEFAULT_MAXIMUM,
            "requires_verified_customer": True,
            "allow_ai_initiation": True,
            "approval_sla_hours": 24,
            "is_active": True,
        },
    )
    return row
