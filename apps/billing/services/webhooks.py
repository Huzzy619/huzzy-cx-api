"""Handle Lago inbound webhooks (wallet TX bridge + invoice checkout)."""

import base64
import hashlib
import hmac
import logging
from decimal import Decimal, InvalidOperation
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
from apps.billing.services.seat_charges import compute_seat_charges
from apps.billing.services.subscriptions import active_seat_count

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
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()
    provided = signature_header.strip().removeprefix("sha256=")
    return hmac.compare_digest(digest.hex(), provided) or hmac.compare_digest(
        base64.b64encode(digest).decode("ascii"), provided
    )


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
    elif webhook_type == "invoice.paid_credit_added":
        invoice = _invoice_object(payload)
        payment_status = str(invoice.get("payment_status") or "").lower()
        if payment_status in {"succeeded", "paid"}:
            result = await _on_invoice_payment(payload)
        else:
            result = await _on_invoice_created(payload)
    elif "invoice" in webhook_type and (
        "payment_status" in webhook_type or webhook_type.endswith(".paid")
    ):
        result = await _on_invoice_payment(payload)
    elif webhook_type in {"invoice.created", "invoice.finalized"}:
        result = await _on_invoice_created(payload)
    elif "subscription" in webhook_type and "started" in webhook_type:
        result = await _on_subscription_started(payload)
    elif "subscription" in webhook_type and any(
        event in webhook_type for event in ("terminated", "cancelled", "canceled")
    ):
        result = await _on_subscription_terminated(payload)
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
    if status != "settled":
        return {
            "handled": False,
            "reason": "wallet_transaction_not_settled",
            "status": status,
        }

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
        except (TypeError, ValueError):
            continue
        if value > 0:
            return int(value)
    # Some payloads nest under transaction_type + amount.
    try:
        return max(0, int(float(tx.get("credit_amount") or 0)))
    except (TypeError, ValueError):
        return 0


async def _on_invoice_created(payload: dict) -> dict:
    invoice = _invoice_object(payload)
    lago_id = str(invoice.get("lago_id") or invoice.get("id") or "")
    if not lago_id:
        return {"handled": False, "reason": "missing_invoice_id"}

    currency = str(invoice.get("currency") or "NGN").upper()
    is_wallet_top_up = _is_wallet_top_up_invoice(payload, invoice)
    purpose = (
        BillingPaymentIntent.Purpose.WALLET_TOP_UP
        if is_wallet_top_up
        else BillingPaymentIntent.Purpose.INVOICE
    )
    lago_amount_cents = int(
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
    subscription_ids = _invoice_subscription_external_ids(invoice)
    intent_payload = (
        {"lago_subscription_external_ids": subscription_ids}
        if subscription_ids
        else None
    )

    email = ""
    seat_charges = None
    organisation = None
    if link is not None:
        from apps.organisations.models import Organisation

        organisation = await Organisation.objects.filter(
            id=link.organisation_id
        ).afirst()
        email = getattr(organisation, "billing_email", "") or ""
        if not is_wallet_top_up:
            plan_code = link.pending_plan_code or link.plan_code
            seat_count = await active_seat_count(organisation_id=link.organisation_id)
            seat_charges = compute_seat_charges(
                plan_code=plan_code, seat_count=seat_count
            )

    amount_cents = lago_amount_cents + int(
        (seat_charges or {}).get("amount_cents") or 0
    )

    if currency == "USD":
        intent = await checkout_from_invoice_dict(
            invoice=invoice,
            link=link,
            organisation=organisation,
            email=email,
            purpose=purpose,
            intent_payload=intent_payload,
            seat_charges=seat_charges,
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
        organisation=organisation,
        email=email,
        purpose=purpose,
        intent_payload=intent_payload,
        seat_charges=seat_charges,
    )
    if intent is None:
        return {"handled": False, "reason": "checkout_failed", "invoice_id": lago_id}

    if is_wallet_top_up:
        credits = _wallet_top_up_credits(invoice)
        if credits > 0:
            intent.provider_payload = {
                **(intent.provider_payload or {}),
                "kora_wallet_top_up": {
                    "credits": credits,
                    "lago_wallet_transaction_id": "",
                },
            }
            await intent.asave(update_fields=["provider_payload", "updated_at"])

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
    elif amount_cents == 0:
        await _reconcile_paid_invoice(intent)

    return {
        "handled": True,
        "action": "paystack_checkout",
        "invoice_id": lago_id,
        "payment_reference": intent.reference,
        "checkout_url": intent.authorization_url or None,
        "status": intent.status,
    }


async def _on_invoice_payment(payload: dict) -> dict:
    invoice = _invoice_object(payload)
    lago_id = str(invoice.get("lago_id") or invoice.get("id") or "")
    if not lago_id:
        return {"handled": False, "reason": "missing_invoice_id"}
    intent = await BillingPaymentIntent.objects.filter(
        lago_invoice_id=lago_id,
        status=BillingPaymentIntent.Status.SUCCEEDED,
    ).afirst()
    reconciled = await _reconcile_paid_invoice(intent) if intent else False
    return {
        "handled": True,
        "action": "reconcile_subscription_invoice",
        "invoice_id": lago_id,
        "subscription_activated": reconciled,
    }


async def _reconcile_paid_invoice(intent: BillingPaymentIntent | None) -> bool:
    if intent is None or intent.organisation_id is None:
        return False
    from apps.billing.services.subscriptions import reconcile_paid_subscription_invoice

    return await reconcile_paid_subscription_invoice(
        organisation_id=intent.organisation_id,
        lago_invoice_id=intent.lago_invoice_id,
    )


async def _on_subscription_started(payload: dict) -> dict:
    subscription = (
        payload.get("subscription")
        or (payload.get("data") or {}).get("subscription")
        or payload.get("object")
        or {}
    )
    external_id = str(subscription.get("external_id") or "")
    if not external_id:
        return {"handled": False, "reason": "missing_subscription_external_id"}
    from apps.billing.services.subscriptions import (
        reconcile_paid_subscription_for_external_id,
    )

    activated = await reconcile_paid_subscription_for_external_id(
        external_id=external_id
    )
    return {
        "handled": True,
        "action": "reconcile_started_subscription",
        "external_subscription_id": external_id,
        "subscription_activated": activated,
    }


async def _on_subscription_terminated(payload: dict) -> dict:
    subscription = (
        payload.get("subscription")
        or (payload.get("data") or {}).get("subscription")
        or payload.get("object")
        or {}
    )
    external_id = str(subscription.get("external_id") or "")
    if not external_id:
        return {"handled": False, "reason": "missing_subscription_external_id"}
    from apps.billing.services.subscriptions import reconcile_subscription_terminated

    reconciled = await reconcile_subscription_terminated(external_id=external_id)
    return {
        "handled": True,
        "action": "reconcile_terminated_subscription",
        "external_subscription_id": external_id,
        "subscription_reconciled": reconciled,
    }


def _invoice_subscription_external_ids(invoice: dict) -> list[str]:
    candidates: list[str] = []

    def add(value: dict | None, *, allow_external_id: bool = False) -> None:
        if not isinstance(value, dict):
            return
        external_id = value.get("external_subscription_id")
        if allow_external_id:
            external_id = external_id or value.get("external_id")
        if external_id:
            candidates.append(str(external_id))

    add(invoice)
    add(invoice.get("subscription"), allow_external_id=True)
    subscriptions = invoice.get("subscriptions")
    if isinstance(subscriptions, list):
        for subscription in subscriptions:
            add(subscription, allow_external_id=True)
    fees = invoice.get("fees")
    if isinstance(fees, list):
        for fee in fees:
            if isinstance(fee, dict):
                add(fee.get("subscription"), allow_external_id=True)
                item = fee.get("item")
                if (
                    isinstance(item, dict)
                    and "subscription" in str(item.get("item_type") or "").lower()
                ):
                    add(item, allow_external_id=True)
    return list(dict.fromkeys(candidates))


def _is_wallet_top_up_invoice(payload: dict, invoice: dict) -> bool:
    if payload.get("webhook_type") == "invoice.paid_credit_added":
        return True
    if str(invoice.get("invoice_type") or "").lower() != "credit":
        return False
    fees = invoice.get("fees")
    return isinstance(fees, list) and any(
        isinstance(fee, dict)
        and isinstance(fee.get("item"), dict)
        and fee["item"].get("item_type") == "WalletTransaction"
        for fee in fees
    )


def _wallet_top_up_credits(invoice: dict) -> int:
    fees = invoice.get("fees")
    if not isinstance(fees, list):
        return 0
    total = 0
    for fee in fees:
        if (
            not isinstance(fee, dict)
            or not isinstance(fee.get("item"), dict)
            or fee["item"].get("item_type") != "WalletTransaction"
        ):
            continue
        try:
            units = Decimal(str(fee.get("units") or "0"))
        except (InvalidOperation, ValueError):
            continue
        if units > 0 and units == units.to_integral_value():
            total += int(units)
    return total
