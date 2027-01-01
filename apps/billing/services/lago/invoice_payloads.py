"""Reading Lago webhook and invoice payloads. Pure functions, no I/O."""

from decimal import Decimal, InvalidOperation
from typing import Any

# Invoice ids Kora makes up when Lago raised no invoice for a subscription.
DIRECT_INVOICE_PREFIX = "kora-sub-"


def is_direct_invoice_id(invoice_id: str) -> bool:
    return str(invoice_id).startswith(DIRECT_INVOICE_PREFIX)


def webhook_object(payload: dict, key: str) -> dict:
    """The ``key`` object of a webhook, wherever this payload shape puts it."""

    return (
        payload.get(key)
        or (payload.get("data") or {}).get(key)
        or payload.get("object")
        or {}
    )


def invoice_id(invoice: dict) -> str:
    return str(invoice.get("lago_id") or invoice.get("id") or "")


def invoice_total_cents(invoice: dict) -> int:
    return int(
        invoice.get("total_amount_cents") or invoice.get("fees_amount_cents") or 0
    )


def invoice_age(invoice: dict) -> str:
    """Sort key: a later invoice sorts higher."""

    return str(invoice.get("created_at") or invoice.get("lago_id") or "")


def is_credit_type(invoice: dict) -> bool:
    return str(invoice.get("invoice_type") or "").lower() == "credit"


def wallet_transaction_fees(invoice: dict) -> list[dict]:
    fees = invoice.get("fees")
    if not isinstance(fees, list):
        return []

    return [
        fee
        for fee in fees
        if isinstance(fee, dict)
        and isinstance(fee.get("item"), dict)
        and fee["item"].get("item_type") == "WalletTransaction"
    ]


def wallet_top_up_credits(invoice: dict) -> int:
    """Whole credits bought on this invoice."""

    total = 0
    for fee in wallet_transaction_fees(invoice):
        try:
            units = Decimal(str(fee.get("units") or "0"))
        except InvalidOperation, ValueError:
            continue
        if units > 0 and units == units.to_integral_value():
            total += int(units)

    return total


def _subscription_id(value: Any, *, allow_external_id: bool) -> str:
    if not isinstance(value, dict):
        return ""

    external_id = value.get("external_subscription_id")

    if allow_external_id:
        external_id = external_id or value.get("external_id")

    return str(external_id) if external_id else ""


def _subscription_fee_item(fee: dict) -> dict | None:
    item = fee.get("item")
    if (
        isinstance(item, dict)
        and "subscription" in str(item.get("item_type") or "").lower()
    ):
        return item

    return None


def subscription_external_ids(
    invoice: dict, *, include_fee_items: bool = False
) -> list[str]:
    """Subscription external ids named anywhere on an invoice, without repeats.

    ``include_fee_items`` also reads fee items of a subscription type: the
    webhook handler does, checkout polling does not.
    """

    found = [_subscription_id(invoice, allow_external_id=False)]
    nested = [invoice.get("subscription")]
    subscriptions = invoice.get("subscriptions")
    if isinstance(subscriptions, list):
        nested.extend(subscriptions)

    fees = invoice.get("fees")
    if isinstance(fees, list):
        for fee in fees:
            if not isinstance(fee, dict):
                continue

            nested.append(fee.get("subscription"))

            if include_fee_items:
                nested.append(_subscription_fee_item(fee))

    found.extend(_subscription_id(value, allow_external_id=True) for value in nested)
    return list(dict.fromkeys(filter(None, found)))
