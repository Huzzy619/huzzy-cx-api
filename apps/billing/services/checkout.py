"""Start PSP checkout for Lago invoices (idempotent by invoice id / reference)."""

import asyncio
import logging
from typing import Any

from django.conf import settings

from apps.billing.lago_client import (
    LagoClient,
    extract_invoice_id_from_wallet_tx,
    extract_wallet_transaction_id,
    lago_configured,
)
from apps.billing.models import BillingCustomerLink, BillingPaymentIntent
from apps.billing.payment_gateways import get_gateway
from apps.billing.payment_gateways.paystack.client import PaystackError
from apps.billing.payment_gateways.utils import invoice_reference
from apps.common.exceptions import ServiceUnavailableError, ValidationError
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
    intent_payload: dict[str, Any] | None = None,
) -> BillingPaymentIntent:
    """Create or reuse a BillingPaymentIntent and initialize PSP checkout.

    Does **not** mark the Lago invoice paid — that happens on Paystack webhook.
    """

    reference = invoice_reference(lago_invoice_id)
    existing = await BillingPaymentIntent.objects.filter(reference=reference).afirst()
    if existing is not None:
        if intent_payload:
            existing.provider_payload = {
                **(existing.provider_payload or {}),
                **intent_payload,
            }
            await existing.asave(update_fields=["provider_payload", "updated_at"])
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
                "provider_payload": {
                    "skipped": True,
                    "reason": "zero_amount",
                    **(intent_payload or {}),
                },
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
                "provider_payload": {
                    "observe_stripe": True,
                    **(intent_payload or {}),
                },
                "idempotency_key": idempotency_key,
            },
        )
        return intent

    gateway = get_gateway(gateway_key or "paystack")
    api_base = getattr(settings, "PUBLIC_API_BASE_URL", "") or ""
    callback_url = (
        f"{api_base.rstrip('/')}/api/v1/billing/paystack/callback" if api_base else ""
    )

    try:
        session = await gateway.initialize_checkout(
            email=email or getattr(settings, "DEFAULT_FROM_EMAIL", "no-reply@kora.cx"),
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
    except PaystackError as exc:
        provider_message = exc.body.get("message") if isinstance(exc.body, dict) else ""
        if str(provider_message).casefold() == "duplicate transaction reference":
            # A concurrent webhook/request may have initialized this invoice first.
            for _ in range(10):
                existing = await BillingPaymentIntent.objects.filter(
                    reference=reference
                ).afirst()
                if existing is not None and existing.authorization_url:
                    return existing
                await asyncio.sleep(0.1)
            await BillingPaymentIntent.objects.aupdate_or_create(
                reference=reference,
                defaults={
                    "organisation": organisation,
                    "gateway": gateway.name,
                    "purpose": purpose,
                    "lago_invoice_id": lago_invoice_id,
                    "amount_cents": amount_cents,
                    "currency": currency_u,
                    "status": BillingPaymentIntent.Status.CREATED,
                    "authorization_url": "",
                    "provider_payload": {
                        "checkout_initialization": {
                            "provider": "paystack",
                            "status": "duplicate_reference",
                        },
                        **(intent_payload or {}),
                    },
                    "idempotency_key": idempotency_key,
                },
            )
            raise ServiceUnavailableError(
                "Another checkout is still being created. Refresh before retrying."
            ) from exc

        intent_status = (
            BillingPaymentIntent.Status.FAILED
            if exc.status_code is not None and 400 <= exc.status_code < 500
            else BillingPaymentIntent.Status.CREATED
        )
        provider_payload = {
            "checkout_initialization": {
                "provider": "paystack",
                "status_code": exc.status_code,
            },
            **(intent_payload or {}),
        }
        await BillingPaymentIntent.objects.aupdate_or_create(
            reference=reference,
            defaults={
                "organisation": organisation,
                "gateway": gateway.name,
                "purpose": purpose,
                "lago_invoice_id": lago_invoice_id,
                "amount_cents": amount_cents,
                "currency": currency_u,
                "status": intent_status,
                "authorization_url": "",
                "provider_payload": provider_payload,
                "idempotency_key": idempotency_key,
            },
        )
        logger.warning(
            "Paystack checkout initialization failed reference=%s status=%s",
            reference,
            exc.status_code,
        )
        if (
            exc.status_code == 400
            and isinstance(provider_message, str)
            and "email" in provider_message.casefold()
        ):
            raise ValidationError(
                "Paystack rejected the billing email. Update it in Organisation "
                "settings and try again."
            ) from exc
        if intent_status == BillingPaymentIntent.Status.CREATED:
            raise ServiceUnavailableError(
                "Checkout status is being reconciled. Refresh before retrying."
            ) from exc
        raise ServiceUnavailableError(
            "Paystack could not start checkout. Check billing details and try again."
        ) from exc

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
            "provider_payload": {
                **(session.raw or {}),
                **(intent_payload or {}),
            },
            "idempotency_key": idempotency_key,
        },
    )
    return intent


async def resolve_pending_invoice_for_customer(
    *,
    external_customer_id: str,
    wallet_tx_response: dict | None = None,
    wallet_transaction_id: str = "",
    attempts: int = 5,
    delay_seconds: float = 0.4,
) -> dict[str, Any] | None:
    """Find the invoice Lago created for a wallet top-up transaction.

    Lago creates the invoice asynchronously, so the create response may not
    carry ``lago_invoice_id`` yet. Poll the wallet transaction first, then fall
    back to the newest pending invoice — never the oldest, which may belong to
    an abandoned top-up of a different amount.
    """

    if not lago_configured():
        return None

    invoice_id = extract_invoice_id_from_wallet_tx(wallet_tx_response or {})
    tx_id = wallet_transaction_id or extract_wallet_transaction_id(
        wallet_tx_response or {}
    )
    async with LagoClient() as client:
        for attempt in range(max(1, attempts)):
            if not invoice_id and tx_id:
                try:
                    payload = await client.get_wallet_transaction(lago_id=tx_id)
                    if isinstance(payload, dict):
                        invoice_id = extract_invoice_id_from_wallet_tx(payload)
                except Exception:  # noqa: BLE001
                    logger.info("Lago get_wallet_transaction %s failed", tx_id)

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

            # The invoice for this transaction is created shortly after the
            # wallet transaction. Only fall back to the newest pending invoice
            # once polling has had a chance, otherwise an abandoned top-up's
            # invoice could be charged instead.
            if attempt + 1 >= attempts:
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
                    return max(
                        invoices,
                        key=lambda inv: str(
                            inv.get("created_at") or inv.get("lago_id") or ""
                        ),
                    )
            await asyncio.sleep(delay_seconds)
    return None


async def checkout_from_invoice_dict(
    *,
    invoice: dict[str, Any],
    link: BillingCustomerLink | None,
    email: str = "",
    purpose: str = BillingPaymentIntent.Purpose.INVOICE,
    idempotency_key: str = "",
    intent_payload: dict[str, Any] | None = None,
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
        email=billing_email
        or getattr(settings, "DEFAULT_FROM_EMAIL", "no-reply@kora.cx"),
        organisation=org,
        purpose=purpose,
        idempotency_key=idempotency_key,
        intent_payload=intent_payload,
    )
