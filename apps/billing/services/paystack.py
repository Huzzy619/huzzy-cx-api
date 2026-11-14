"""Back-compat shim — prefer ``apps.billing.payment_gateways``."""

from __future__ import annotations

from typing import Any

from apps.billing.payment_gateways.paystack import (
    PaystackError,
    PaystackNotConfiguredError,
    charge_amount,
    paystack_configured,
)
from apps.billing.payment_gateways.utils import invoice_reference

__all__ = [
    "PaystackError",
    "PaystackNotConfiguredError",
    "charge_invoice",
    "paystack_configured",
]


async def charge_invoice(
    *,
    amount_cents: int,
    email: str,
    reference: str,
    currency: str = "NGN",
    metadata: dict | None = None,
) -> dict[str, Any]:
    """Initialize a Paystack checkout for a Lago invoice (legacy helper)."""

    if amount_cents <= 0:
        return {"status": "skipped", "reason": "zero_amount"}

    session = await charge_amount(
        email=email,
        amount_cents=amount_cents,
        reference=reference or invoice_reference("unknown"),
        currency=currency,
        metadata=metadata,
    )
    raw = session.raw or {}
    if raw.get("stub"):
        return {
            "status": "success",
            "data": {
                "reference": session.reference,
                "authorization_url": session.authorization_url,
                "stub": True,
            },
        }
    return {
        "status": True,
        "data": {
            "reference": session.reference,
            "authorization_url": session.authorization_url,
            "access_code": session.access_code,
            **(raw.get("data") if isinstance(raw.get("data"), dict) else {}),
        },
    }
