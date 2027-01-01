"""Kora-owned seat charges for Free Forever Lago (no fixed-charge overrides)."""

from __future__ import annotations

from apps.billing.plan_catalog import PlanSpec, plan_for_code
from apps.identity.models import OrganisationMembership


async def active_seat_count(*, organisation_id) -> int:
    return await OrganisationMembership.objects.filter(
        organisation_id=organisation_id,
        status=OrganisationMembership.Status.ACTIVE,
    ).acount()


async def seat_charges_for_organisation(
    *, organisation_id, plan_code: str | None
) -> dict:
    """``compute_seat_charges`` for the organisation's active members."""

    seat_count = await active_seat_count(organisation_id=organisation_id)
    return compute_seat_charges(plan_code=plan_code, seat_count=seat_count)


def seat_period_months(spec: PlanSpec) -> int:
    """Seats are prepaid for the full plan interval (monthly=1, yearly=12)."""

    return spec.interval_months


def compute_seat_charges(
    *,
    plan_code: str | None,
    seat_count: int,
) -> dict:
    """Return seat add-on breakdown for a subscription checkout.

    Amount is ``seat_amount_cents × seat_count × period_months``. Free / unknown
    plans and non-positive seat counts yield a zero add-on.
    """

    spec = plan_for_code(plan_code)
    units = max(int(seat_count), 0)
    if spec.rank == 0 or units == 0 or spec.seat_amount_cents <= 0:
        return {
            "plan_code": spec.code,
            "units": units,
            "unit_amount_cents": spec.seat_amount_cents,
            "period_months": seat_period_months(spec),
            "amount_cents": 0,
        }

    period_months = seat_period_months(spec)
    return {
        "plan_code": spec.code,
        "units": units,
        "unit_amount_cents": spec.seat_amount_cents,
        "period_months": period_months,
        "amount_cents": spec.seat_amount_cents * units * period_months,
    }
