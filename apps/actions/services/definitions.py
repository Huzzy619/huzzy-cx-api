"""Manage high-risk action definitions: the approval policy for each action code.

A high-risk integration tool is linked to one of these by ``hra_code``. The
definition decides who approves (``tiers``), the largest amount allowed, and
whether the caller must be verified first.
"""

from decimal import Decimal

from django.db import IntegrityError

from apps.actions.models import HighRiskActionDefinition
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError

APPROVER_ROLES = frozenset({"supervisor", "finance"})
_EDITABLE = (
    "input_schema",
    "currency",
    "tiers",
    "maximum_amount",
    "requires_verified_customer",
    "allow_ai_initiation",
    "compensate_api_ref",
    "approval_sla_hours",
    "is_active",
)


def _clean_tiers(tiers: list[dict]) -> list[dict]:
    """Bounded tiers by amount, then at most one open tier for the rest."""

    if not tiers:
        raise ValidationError("Add at least one approval tier.")

    cleaned: list[dict] = []
    open_tiers = 0
    for tier in tiers:
        roles = [str(r) for r in tier.get("roles") or []]
        if not roles or set(roles) - APPROVER_ROLES:
            raise ValidationError("Tier roles must be supervisor and/or finance.")

        raw = tier.get("max_amount")
        if raw in (None, ""):
            open_tiers += 1
            cleaned.append({"max_amount": None, "roles": roles})
            continue

        amount = Decimal(str(raw))
        if amount <= 0:
            raise ValidationError("A tier's max_amount must be above zero.")

        cleaned.append({"max_amount": f"{amount:.2f}", "roles": roles})

    if open_tiers > 1:
        raise ValidationError("Only one tier may have no max_amount.")

    return cleaned


def _apply(row: HighRiskActionDefinition, data: dict) -> None:
    """Copy the sent fields onto the policy. ``None`` leaves a field as it was."""

    for name in _EDITABLE:
        if name in data and data[name] is not None:
            value = data[name]

            if name == "tiers":
                value = _clean_tiers(value)
            if name == "currency":
                value = str(value).upper()

            setattr(row, name, value)

    if row.maximum_amount is not None and Decimal(str(row.maximum_amount)) <= 0:
        raise ValidationError("maximum_amount must be above zero.")


async def list_definitions(*, organisation_id) -> list[HighRiskActionDefinition]:
    return [
        row
        async for row in HighRiskActionDefinition.objects.filter(
            organisation_id=organisation_id
        ).order_by("code")
    ]


async def get_definition(*, organisation_id, definition_id) -> HighRiskActionDefinition:
    row = await HighRiskActionDefinition.objects.filter(
        organisation_id=organisation_id, pk=definition_id
    ).afirst()
    if row is None:
        raise NotFoundError("High-risk action definition not found.")

    return row


@atomic_core
def create_definition(*, organisation_id, data: dict) -> HighRiskActionDefinition:
    code = str(data.get("code") or "").strip()
    if not code:
        raise ValidationError("code is required.")

    row = HighRiskActionDefinition(organisation_id=organisation_id, code=code)
    _apply(row, data)

    try:
        row.save()
    except IntegrityError as exc:
        raise ValidationError(f"An action with code '{code}' already exists.") from exc

    return row


@atomic_core
def update_definition(
    *, organisation_id, definition_id, data: dict
) -> HighRiskActionDefinition:
    row = (
        HighRiskActionDefinition.objects.select_for_update()
        .filter(organisation_id=organisation_id, pk=definition_id)
        .first()
    )
    if row is None:
        raise NotFoundError("High-risk action definition not found.")

    # The code is what tools link to; changing it would silently unlink them.
    _apply(row, data)
    row.save()  # bumps policy_version when the tiers change

    return row
