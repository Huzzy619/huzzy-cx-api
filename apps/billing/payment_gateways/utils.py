"""Currency helpers for payment gateways."""

from decimal import ROUND_HALF_UP, Decimal

KOBO_PER_NAIRA = 100


def to_minor_units(
    amount: Decimal | int | float | str, *, currency: str = "NGN"
) -> int:
    """Convert major units to minor (kobo for NGN); ints pass through as cents."""

    if isinstance(amount, int):
        return amount

    value = Decimal(str(amount))

    if currency.upper() == "NGN":
        return int(
            (value * KOBO_PER_NAIRA).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )

    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


# References show on checkout pages and bank statements, so they name no provider.
INVOICE_PREFIX = "inv-"
# References made before the rename; still matched so an invoice is never paid twice.
LEGACY_INVOICE_PREFIX = "lago-inv-"


def invoice_reference(lago_invoice_id: str) -> str:
    return f"{INVOICE_PREFIX}{lago_invoice_id}"


def invoice_references(lago_invoice_id: str) -> list[str]:
    """Every reference this invoice may already have a payment under."""

    return [
        invoice_reference(lago_invoice_id),
        f"{LEGACY_INVOICE_PREFIX}{lago_invoice_id}",
    ]
