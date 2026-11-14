"""Handle Lago inbound webhooks (wallet TX bridge + invoice checkout)."""

from __future__ import annotations

import hashlib
import hmac
import logging
from typing import Any

from django.conf import settings

from apps.billing.lago_client import LagoClient, lago_configured
from apps.billing.models import (
    BillingCustomerLink,
    BillingPaymentIntent,
    CreditLedgerEntry,
)
from apps.billing.services import events as billing_events
from apps.billing.services.checkout import checkout_from_invoice_dict
from apps.billing.services.credits import top_up_credits

logger = logging.getLogger(__name__)


def verify_lago_signature(*, body: bytes, signature_header: str) -> bool:
    """HMAC-SHA256 of raw body with LAGO_WEBHOOK_SECRET.

    Lago sends a signature header; when secret is empty in DEBUG, accept so
    local Compose can be exercised without webhook crypto setup.
    """

    secret = getattr(settings, "LAGO_WEBHOOK_SECRET", "") or ""
    if not secret:
        return bool(getattr(settings, "DEBUG", False))
    if not signature_header:
        return False
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    # Accept raw hex or `sha256=<hex>` forms.
    provided = signature_header.removeprefix("sha256=")
    return hmac.compare_digest(digest, provided)


async def handle_lago_webhook(
    payload: dict[str, Any],
    *,
    provider_log_id: str | None = None,
) -> dict[str, Any]:
    webhook_type = str(
        payload.get("webhook_type")
        or payload.get("event_type")
        or payload.get("object_type")
        or ""
    )
    if "wallet_transaction" in webhook_type:
        result = await _on_wallet_transaction(payload)
    elif "invoice" in webhook_type and "payment" not in webhook_type:
        result = await _on_invoice_created(payload)
    else:
        logger.info("Ignoring Lago webhook type=%s", webhook_type)
        result = {"handled": False, "reason": "unhandled_type", "type": webhook_type}

    if provider_log_id:
        result = {**result, "provider_log_id": provider_log_id}
    return result


def _links():
    return BillingCustomerLink.objects.select_related("organisation")


def _wallet_object(payload: dict) -> dict:
    return (
        payload.get("wallet_transaction")
        or (payload.get("data") or {}).get("wallet_transaction")
        or payload.get("object")
        or {}
    )


def _invoice_object(payload: dict) -> dict:
    return (
        payload.get("invoice")
        or (payload.get("data") or {}).get("invoice")
        or payload.get("object")
        or {}
    )


async def _on_wallet_transaction(payload: dict) -> dict:
    tx = _wallet_object(payload)
    lago_id = str(tx.get("lago_id") or tx.get("id") or "")
    if not lago_id:
        return {"handled": False, "reason": "missing_tx_id"}

    status = str(tx.get("status") or "").lower()
    # Prefer settled / purchased credits that increase balance.
    credit_amount = _credit_delta(tx)
    if credit_amount <= 0:
        return {"handled": False, "reason": "non_credit_tx", "status": status}

    external_customer_id = str(
        tx.get("external_customer_id")
        or (tx.get("customer") or {}).get("external_id")
        or ""
    )
    link = None
    if external_customer_id:
        link = await _links().filter(external_customer_id=external_customer_id).afirst()
    if link is None:
        wallet_id = str(tx.get("wallet_id") or tx.get("lago_wallet_id") or "")
        if wallet_id:
            link = await _links().filter(lago_wallet_id=wallet_id).afirst()
    if link is None:
        logger.warning("No BillingCustomerLink for wallet TX %s", lago_id)
        return {"handled": False, "reason": "unknown_customer"}

    await top_up_credits(
        organisation=link.organisation,
        amount=credit_amount,
        idempotency_key=f"lago:{lago_id}",
        reason=CreditLedgerEntry.Reason.TOP_UP,
        metadata={
            "source": "lago_wallet_transaction",
            "lago_tx_id": lago_id,
            "status": status,
        },
    )
    return {
        "handled": True,
        "action": "top_up_credits",
        "amount": credit_amount,
        "organisation_id": str(link.organisation_id),
    }


def _credit_delta(tx: dict) -> int:
    """Parse Lago wallet TX into whole credits for OrgCreditWallet."""

    for key in ("credit_amount", "amount", "paid_credits", "granted_credits"):
        raw = tx.get(key)
        if raw is None:
            continue
        try:
            value = float(raw)
        except TypeError, ValueError:
            continue
        if value > 0:
            return int(value)
    # Some payloads nest under transaction_type + amount.
    try:
        return max(0, int(float(tx.get("credit_amount") or 0)))
    except TypeError, ValueError:
        return 0


async def _on_invoice_created(payload: dict) -> dict:
    invoice = _invoice_object(payload)
    lago_id = str(invoice.get("lago_id") or invoice.get("id") or "")
    if not lago_id:
        return {"handled": False, "reason": "missing_invoice_id"}

    currency = str(invoice.get("currency") or "NGN").upper()
    amount_cents = int(
        invoice.get("total_amount_cents") or invoice.get("fees_amount_cents") or 0
    )
    external_customer_id = str(
        invoice.get("external_customer_id")
        or (invoice.get("customer") or {}).get("external_id")
        or ""
    )
    link = (
        await _links().filter(external_customer_id=external_customer_id).afirst()
        if external_customer_id
        else None
    )

    email = ""
    if link is not None:
        email = getattr(link.organisation, "billing_email", "") or ""

    if currency == "USD":
        intent = await checkout_from_invoice_dict(
            invoice=invoice,
            link=link,
            email=email,
            purpose=BillingPaymentIntent.Purpose.INVOICE,
        )
        if intent is not None and amount_cents > 0:
            await billing_events.invoice_ready(intent, invoice)
        return {
            "handled": True,
            "action": "observe_stripe",
            "invoice_id": lago_id,
            "payment_reference": intent.reference if intent else None,
        }

    intent = await checkout_from_invoice_dict(
        invoice=invoice,
        link=link,
        email=email or "billing@localhost",
        purpose=BillingPaymentIntent.Purpose.INVOICE,
    )
    if intent is None:
        return {"handled": False, "reason": "checkout_failed", "invoice_id": lago_id}

    # Dev-only escape hatch: mark Lago paid immediately after initialize.
    if (
        lago_configured()
        and amount_cents > 0
        and (
            (intent.provider_payload or {}).get("stub")
            or getattr(settings, "LAGO_MARK_INVOICE_PAID_ON_INIT", False)
        )
    ):
        async with LagoClient() as client:
            await client.update_invoice_payment_status(
                lago_invoice_id=lago_id, payment_status="succeeded"
            )
        intent.status = BillingPaymentIntent.Status.SUCCEEDED
        await intent.asave(update_fields=["status", "updated_at"])

    if amount_cents > 0 and intent.status != BillingPaymentIntent.Status.SUCCEEDED:
        await billing_events.invoice_ready(intent, invoice)

    return {
        "handled": True,
        "action": "paystack_checkout",
        "invoice_id": lago_id,
        "payment_reference": intent.reference,
        "checkout_url": intent.authorization_url or None,
        "status": intent.status,
    }
