"""Start PSP checkout for Lago invoices (idempotent by invoice id / reference)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from django.conf import settings

from apps.billing.lago_client import (
    LagoClient,
    extract_invoice_id_from_wallet_tx,
    lago_configured,
)
from apps.billing.models import BillingCustomerLink, BillingPaymentIntent
from apps.billing.payment_gateways import get_gateway
from apps.billing.payment_gateways.utils import invoice_reference
from apps.organisations.models import Organisation

logger = logging.getLogger(__name__)


async def start_invoice_checkout(
    *,
    lago_invoice_id: str,
    amount_cents: int,
    currency: str,
    email: str,
    organisation: Organisation | None = None,
    purpose: str = BillingPaymentIntent.Purpose.INVOICE,
    idempotency_key: str = "",
    gateway_name: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> BillingPaymentIntent:
    """Create or reuse a BillingPaymentIntent and initialize PSP checkout.

    Does **not** mark the Lago invoice paid — that happens on Paystack webhook.
    """

    reference = invoice_reference(lago_invoice_id)
    existing = await BillingPaymentIntent.objects.filter(reference=reference).afirst()
    if existing is not None:
        if existing.status == BillingPaymentIntent.Status.SUCCEEDED:
            return existing
        if existing.authorization_url and existing.status in {
            BillingPaymentIntent.Status.PENDING,
            BillingPaymentIntent.Status.CREATED,
        }:
            return existing

    if amount_cents <= 0:
        intent, _ = await BillingPaymentIntent.objects.aupdate_or_create(
            reference=reference,
            defaults={
                "organisation": organisation,
                "gateway": gateway_name or BillingPaymentIntent.Gateway.PAYSTACK,
                "purpose": purpose,
                "lago_invoice_id": lago_invoice_id,
                "amount_cents": 0,
                "currency": (currency or "NGN").upper(),
                "status": BillingPaymentIntent.Status.SUCCEEDED,
                "authorization_url": "",
                "provider_payload": {"skipped": True, "reason": "zero_amount"},
                "idempotency_key": idempotency_key,
            },
        )
        return intent

    currency_u = (currency or "NGN").upper()
    gateway_key = (gateway_name or "").strip().lower() or None
    if currency_u == "USD":
        # Stripe is native inside Lago; Kora only records an observe intent.
        intent, _ = await BillingPaymentIntent.objects.aupdate_or_create(
            reference=reference,
            defaults={
                "organisation": organisation,
                "gateway": BillingPaymentIntent.Gateway.STRIPE,
                "purpose": purpose,
                "lago_invoice_id": lago_invoice_id,
                "amount_cents": amount_cents,
                "currency": currency_u,
                "status": BillingPaymentIntent.Status.PENDING,
                "authorization_url": "",
                "provider_payload": {"observe_stripe": True},
                "idempotency_key": idempotency_key,
            },
        )
        return intent

    gateway = get_gateway(gateway_key or "paystack")
    callback = getattr(settings, "PUBLIC_WEBHOOK_BASE_URL", "") or ""
    callback_url = (
        f"{callback.rstrip('/')}/billing/paystack/callback" if callback else ""
    )

    session = await gateway.initialize_checkout(
        email=email or "billing@localhost",
        amount_cents=amount_cents,
        reference=reference,
        currency=currency_u,
        callback_url=callback_url,
        metadata={
            "lago_invoice_id": lago_invoice_id,
            "organisation_id": str(organisation.id) if organisation else "",
            **(metadata or {}),
        },
    )

    intent, _ = await BillingPaymentIntent.objects.aupdate_or_create(
        reference=reference,
        defaults={
            "organisation": organisation,
            "gateway": gateway.name,
            "purpose": purpose,
            "lago_invoice_id": lago_invoice_id,
            "amount_cents": amount_cents,
            "currency": currency_u,
            "status": BillingPaymentIntent.Status.PENDING,
            "authorization_url": session.authorization_url,
            "provider_payload": session.raw or {},
            "idempotency_key": idempotency_key,
        },
    )
    return intent


async def resolve_pending_invoice_for_customer(
    *,
    external_customer_id: str,
    wallet_tx_response: dict | None = None,
    attempts: int = 3,
    delay_seconds: float = 0.4,
) -> dict[str, Any] | None:
    """Find a pending Lago invoice after a wallet top-up transaction."""

    if not lago_configured():
        return None

    invoice_id = extract_invoice_id_from_wallet_tx(wallet_tx_response or {})
    async with LagoClient() as client:
        if invoice_id:
            try:
                payload = await client.get_invoice(lago_invoice_id=invoice_id)
                invoice = payload.get("invoice") or payload
                if isinstance(invoice, dict) and (
                    invoice.get("lago_id") or invoice.get("id")
                ):
                    return invoice
            except Exception:  # noqa: BLE001
                logger.info("Lago get_invoice %s failed; listing", invoice_id)

        for attempt in range(max(1, attempts)):
            try:
                listed = await client.list_invoices(
                    external_customer_id=external_customer_id,
                    payment_status="pending",
                    per_page=5,
                )
            except Exception:  # noqa: BLE001
                logger.exception("Lago list_invoices failed")
                listed = {}
            invoices = listed.get("invoices") or []
            if invoices:
                return invoices[0]
            if attempt + 1 < attempts:
                await asyncio.sleep(delay_seconds)
    return None


async def checkout_from_invoice_dict(
    *,
    invoice: dict[str, Any],
    link: BillingCustomerLink | None,
    email: str = "",
    purpose: str = BillingPaymentIntent.Purpose.INVOICE,
    idempotency_key: str = "",
) -> BillingPaymentIntent | None:
    lago_id = str(invoice.get("lago_id") or invoice.get("id") or "")
    if not lago_id:
        return None
    amount_cents = int(
        invoice.get("total_amount_cents") or invoice.get("fees_amount_cents") or 0
    )
    currency = str(invoice.get("currency") or (link.currency if link else "NGN"))
    org = link.organisation if link else None
    billing_email = email
    if not billing_email and org is not None:
        billing_email = getattr(org, "billing_email", "") or ""
    return await start_invoice_checkout(
        lago_invoice_id=lago_id,
        amount_cents=amount_cents,
        currency=currency,
        email=billing_email or "billing@localhost",
        organisation=org,
        purpose=purpose,
        idempotency_key=idempotency_key,
    )
