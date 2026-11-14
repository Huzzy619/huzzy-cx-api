"""Currency helpers for payment gateways."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

KOBO_PER_NAIRA = 100


def to_minor_units(
    amount: Decimal | int | float | str, *, currency: str = "NGN"
) -> int:
    """Convert major units to minor (kobo for NGN). Amounts already in cents pass through as int."""

    if isinstance(amount, int):
        return amount
    value = Decimal(str(amount))
    if currency.upper() == "NGN":
        return int(
            (value * KOBO_PER_NAIRA).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def invoice_reference(lago_invoice_id: str) -> str:
    return f"lago-inv-{lago_invoice_id}"
