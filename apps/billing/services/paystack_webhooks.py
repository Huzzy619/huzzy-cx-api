"""Handle Paystack inbound webhooks (confirm charge → mark Lago invoice paid)."""

from __future__ import annotations

import logging
from typing import Any

from apps.billing.lago_client import LagoClient, lago_configured
from apps.billing.models import BillingPaymentIntent
from apps.billing.payment_gateways import get_gateway
from apps.billing.payment_gateways.paystack.models import PaystackEvents
from apps.billing.services import events as billing_events
from apps.common.db import atomic_core

logger = logging.getLogger(__name__)


async def handle_paystack_webhook(
    payload: dict[str, Any],
    *,
    provider_log_id: str | None = None,
) -> dict[str, Any]:
    event = str(payload.get("event") or "")
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}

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

    settled = await _settle_intent(
        intent_id=intent.pk,
        status=BillingPaymentIntent.Status.SUCCEEDED,
        payload_key="verify",
        payload=verified.raw or {},
        event_data=data,
    )
    if settled is None:
        return already

    if lago_configured() and settled.lago_invoice_id:
        async with LagoClient() as client:
            await client.update_invoice_payment_status(
                lago_invoice_id=settled.lago_invoice_id,
                payment_status="succeeded",
            )

    return {
        "handled": True,
        "action": "mark_lago_paid",
        "reference": reference,
        "invoice_id": settled.lago_invoice_id,
        "organisation_id": str(settled.organisation_id)
        if settled.organisation_id
        else None,
    }


async def _on_charge_failed(data: dict[str, Any]) -> dict[str, Any]:
    reference = str(data.get("reference") or "")
    if not reference:
        return {"handled": False, "reason": "missing_reference"}
    intent = await BillingPaymentIntent.objects.filter(reference=reference).afirst()
    if intent is None:
        return {"handled": False, "reason": "unknown_reference", "reference": reference}
    await _settle_intent(
        intent_id=intent.pk,
        status=BillingPaymentIntent.Status.FAILED,
        payload_key="webhook_failed",
        payload=data,
        event_data=data,
    )
    return {
        "handled": True,
        "action": "mark_failed",
        "reference": reference,
        "invoice_id": intent.lago_invoice_id,
    }
