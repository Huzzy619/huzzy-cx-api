"""Handle Paystack inbound webhooks and settle verified billing intents."""

import logging
from typing import Any

from apps.billing.lago_client import LagoClient, lago_configured
from apps.billing.models import BillingPaymentIntent
from apps.billing.payment_gateways import get_gateway
from apps.billing.payment_gateways.paystack.models import PaystackEvents
from apps.billing.services import events as billing_events
from apps.billing.services.credits import top_up_credits
from apps.common.db import atomic_core

logger = logging.getLogger(__name__)


async def handle_paystack_webhook(
    payload: dict[str, Any],
    *,
    provider_log_id: str | None = None,
) -> dict[str, Any]:
    event = str(payload.get("event") or "")
    data_raw = payload.get("data")
    data: dict[str, Any] = data_raw if isinstance(data_raw, dict) else {}

    if event == PaystackEvents.TRANSACTION_CHARGE_SUCCESS.value:
        result = await _on_charge_success(data)
    elif event in {
        "charge.failed",
        PaystackEvents.TRANSACTION_CHARGE_FAILED.value,
    }:
        result = await _on_charge_failed(data)
    else:
        logger.info("Ignoring Paystack webhook event=%s", event)
        result = {"handled": False, "reason": "unhandled_event", "event": event}

    if provider_log_id:
        result = {**result, "provider_log_id": provider_log_id}
    return result


@atomic_core
def _settle_intent(
    *, intent_id, status: str, payload_key: str, payload: dict, event_data: dict
) -> BillingPaymentIntent | None:
    """Move a not-yet-succeeded intent to ``status`` and record its event.

    Returns ``None`` when the intent already succeeded, so a replayed webhook
    neither changes it nor emits a second receipt.
    """

    intent = (
        BillingPaymentIntent.objects.select_for_update(of=("self",))
        .select_related("organisation")
        .get(pk=intent_id)
    )
    if intent.status == BillingPaymentIntent.Status.SUCCEEDED:
        return None
    intent.status = status
    intent.provider_payload = {**(intent.provider_payload or {}), payload_key: payload}
    if status == BillingPaymentIntent.Status.SUCCEEDED:
        intent.provider_payload["webhook"] = event_data
    intent.save(update_fields=["status", "provider_payload", "updated_at"])
    if status == BillingPaymentIntent.Status.SUCCEEDED:
        billing_events.payment_succeeded.sync(intent, event_data)
        if intent.purpose == BillingPaymentIntent.Purpose.WALLET_TOP_UP:
            top_up = (intent.provider_payload or {}).get("kora_wallet_top_up") or {}
            credits = top_up.get("credits")
            wallet_transaction_id = top_up.get("lago_wallet_transaction_id")
            organisation = intent.organisation
            if (
                isinstance(credits, int)
                and credits > 0
                and isinstance(wallet_transaction_id, str)
                and wallet_transaction_id
                and organisation is not None
            ):
                top_up_credits.sync(
                    organisation=organisation,
                    amount=credits,
                    idempotency_key=f"lago:{wallet_transaction_id}",
                    metadata={
                        "source": "paystack_payment",
                        "lago_tx_id": wallet_transaction_id,
                        "payment_reference": intent.reference,
                    },
                )
    else:
        billing_events.payment_failed.sync(intent, event_data)
    return intent


async def _on_charge_success(data: dict[str, Any]) -> dict[str, Any]:
    reference = str(data.get("reference") or "")
    if not reference:
        return {"handled": False, "reason": "missing_reference"}

    intent = await BillingPaymentIntent.objects.filter(reference=reference).afirst()
    if intent is None:
        logger.warning("No BillingPaymentIntent for Paystack reference %s", reference)
        return {"handled": False, "reason": "unknown_reference", "reference": reference}

    already = {
        "handled": True,
        "action": "already_succeeded",
        "reference": reference,
        "invoice_id": intent.lago_invoice_id,
    }
    if intent.status == BillingPaymentIntent.Status.SUCCEEDED:
        await _mark_lago_invoice_paid(intent)
        return already

    verified = await get_gateway(intent.gateway).verify_transaction(reference)
    if not verified.succeeded:
        await _settle_intent(
            intent_id=intent.pk,
            status=BillingPaymentIntent.Status.FAILED,
            payload_key="verify",
            payload=verified.raw or {},
            event_data=verified.raw or data,
        )
        return {
            "handled": True,
            "action": "verify_failed",
            "reference": reference,
            "status": verified.status,
        }

    if (
        verified.reference != intent.reference
        or verified.amount_cents != intent.amount_cents
        or verified.currency.upper() != intent.currency.upper()
    ):
        mismatch = {
            "status": verified.status,
            "reference": verified.reference,
            "amount_cents": verified.amount_cents,
            "currency": verified.currency,
        }
        logger.error(
            "Paystack verification mismatch reference=%s expected_amount=%s "
            "actual_amount=%s expected_currency=%s actual_currency=%s",
            intent.reference,
            intent.amount_cents,
            verified.amount_cents,
            intent.currency,
            verified.currency,
        )
        await _settle_intent(
            intent_id=intent.pk,
            status=BillingPaymentIntent.Status.FAILED,
            payload_key="verify_mismatch",
            payload=mismatch,
            event_data=data,
        )
        return {
            "handled": True,
            "action": "verification_mismatch",
            "reference": reference,
        }

    settled = await _settle_intent(
        intent_id=intent.pk,
        status=BillingPaymentIntent.Status.SUCCEEDED,
        payload_key="verify",
        payload=verified.raw or {},
        event_data=data,
    )
    if settled is None:
        return already

    await _mark_lago_invoice_paid(settled)

    return {
        "handled": True,
        "action": "mark_lago_paid",
        "reference": reference,
        "invoice_id": settled.lago_invoice_id,
        "organisation_id": (
            str(settled.organisation_id) if settled.organisation_id else None
        ),
    }


async def _mark_lago_invoice_paid(intent: BillingPaymentIntent) -> None:
    provider_payload = intent.provider_payload or {}
    direct_subscription = bool(
        provider_payload.get("kora_direct_subscription_checkout")
    )
    if (
        lago_configured()
        and intent.lago_invoice_id
        and not direct_subscription
        and not str(intent.lago_invoice_id).startswith("kora-sub-")
    ):
        if provider_payload.get("lago_payment_status") != "succeeded":
            async with LagoClient() as client:
                await client.update_invoice_payment_status(
                    lago_invoice_id=intent.lago_invoice_id,
                    payment_status="succeeded",
                )
            intent.provider_payload = {
                **provider_payload,
                "lago_payment_status": "succeeded",
            }
            await intent.asave(update_fields=["provider_payload", "updated_at"])
    elif direct_subscription or str(intent.lago_invoice_id).startswith("kora-sub-"):
        # No Lago invoice to mark; treat Paystack success as payment confirmation.
        intent.provider_payload = {
            **provider_payload,
            "lago_payment_status": "succeeded",
            "kora_direct_payment_confirmed": True,
        }
        await intent.asave(update_fields=["provider_payload", "updated_at"])

    if intent.organisation_id is not None and intent.lago_invoice_id:
        from apps.billing.services.subscriptions import (
            reconcile_paid_subscription_invoice,
        )

        await reconcile_paid_subscription_invoice(
            organisation_id=intent.organisation_id,
            lago_invoice_id=intent.lago_invoice_id,
        )


async def _on_charge_failed(data: dict[str, Any]) -> dict[str, Any]:
    reference = str(data.get("reference") or "")
    if not reference:
        return {"handled": False, "reason": "missing_reference"}
    intent = await BillingPaymentIntent.objects.filter(reference=reference).afirst()
    if intent is None:
        return {"handled": False, "reason": "unknown_reference", "reference": reference}
    settled = await _settle_intent(
        intent_id=intent.pk,
        status=BillingPaymentIntent.Status.FAILED,
        payload_key="webhook_failed",
        payload=data,
        event_data=data,
    )
    if settled is None:
        return {
            "handled": True,
            "action": "already_succeeded",
            "reference": reference,
            "invoice_id": intent.lago_invoice_id,
        }
    return {
        "handled": True,
        "action": "mark_failed",
        "reference": reference,
        "invoice_id": intent.lago_invoice_id,
    }
