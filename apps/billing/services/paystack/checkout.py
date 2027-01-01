"""Start PSP checkout for Lago invoices (idempotent by invoice id / reference)."""

import asyncio
import hashlib
import logging
from dataclasses import dataclass
from typing import Any

from django.conf import settings

from apps.billing.lago_client import (
    LagoClient,
    extract_invoice_id_from_wallet_tx,
    extract_wallet_transaction_id,
    lago_configured,
    lago_session,
)
from apps.billing.models import BillingCustomerLink, BillingPaymentIntent
from apps.billing.payment_gateways import get_gateway
from apps.billing.payment_gateways.base import (
    PaymentGateway,
    PaymentGatewayError,
    PaymentGatewayNotConfiguredError,
)
from apps.billing.payment_gateways.utils import invoice_reference, invoice_references
from apps.billing.plan_catalog import plan_for_code
from apps.billing.services.lago.invoice_payloads import (
    DIRECT_INVOICE_PREFIX,
    invoice_age,
    invoice_id,
    invoice_total_cents,
    is_credit_type,
    subscription_external_ids,
    wallet_transaction_fees,
)
from apps.billing.services.plans.seat_charges import seat_charges_for_organisation
from apps.common.exceptions import ServiceUnavailableError, ValidationError
from apps.organisations.models import Organisation

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class InvoiceCharge:
    """What one checkout is for, whichever way its intent is recorded."""

    reference: str
    lago_invoice_id: str
    organisation: Organisation | None
    purpose: str
    amount_cents: int
    currency: str
    idempotency_key: str
    intent_payload: dict[str, Any] | None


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
    existing = await BillingPaymentIntent.objects.filter(
        reference__in=invoice_references(lago_invoice_id)
    ).afirst()
    if existing is not None:
        # Keep the reference it was started under, old prefix or new.
        reference = existing.reference
        await _merge_payload(existing, intent_payload)

        if _is_reusable(existing):
            return existing

    charge = InvoiceCharge(
        reference=reference,
        lago_invoice_id=lago_invoice_id,
        organisation=organisation,
        purpose=purpose,
        amount_cents=max(amount_cents, 0),
        currency=(currency or "NGN").upper(),
        idempotency_key=idempotency_key,
        intent_payload=intent_payload,
    )

    if charge.amount_cents == 0:
        return await _save_intent(
            charge,
            gateway=gateway_name or BillingPaymentIntent.Gateway.PAYSTACK,
            status=BillingPaymentIntent.Status.SUCCEEDED,
            provider_payload={"skipped": True, "reason": "zero_amount"},
        )

    if charge.currency == "USD":
        # Stripe is native inside Lago; Kora only records an observe intent.
        return await _save_intent(
            charge,
            gateway=BillingPaymentIntent.Gateway.STRIPE,
            status=BillingPaymentIntent.Status.PENDING,
            provider_payload={"observe_stripe": True},
        )

    gateway = get_gateway((gateway_name or "").strip().lower() or None)
    return await _start_gateway_checkout(
        charge, gateway, email=email, metadata=metadata
    )


async def _merge_payload(
    intent: BillingPaymentIntent, intent_payload: dict[str, Any] | None
) -> None:
    if not intent_payload:
        return

    intent.provider_payload = {**(intent.provider_payload or {}), **intent_payload}
    await intent.asave(update_fields=["provider_payload", "updated_at"])


def _is_reusable(intent: BillingPaymentIntent) -> bool:
    """Already paid, or a checkout page is still open for it."""

    if intent.status == BillingPaymentIntent.Status.SUCCEEDED:
        return True
    return bool(intent.authorization_url) and intent.status in {
        BillingPaymentIntent.Status.PENDING,
        BillingPaymentIntent.Status.CREATED,
    }


async def _save_intent(
    charge: InvoiceCharge,
    *,
    gateway: str,
    status: str,
    provider_payload: dict[str, Any],
    authorization_url: str = "",
) -> BillingPaymentIntent:
    intent, _ = await BillingPaymentIntent.objects.aupdate_or_create(
        reference=charge.reference,
        defaults={
            "organisation": charge.organisation,
            "gateway": gateway,
            "purpose": charge.purpose,
            "lago_invoice_id": charge.lago_invoice_id,
            "amount_cents": charge.amount_cents,
            "currency": charge.currency,
            "status": status,
            "authorization_url": authorization_url,
            "provider_payload": {
                **provider_payload,
                **(charge.intent_payload or {}),
            },
            "idempotency_key": charge.idempotency_key,
        },
    )
    return intent


async def _start_gateway_checkout(
    charge: InvoiceCharge,
    gateway: PaymentGateway,
    *,
    email: str,
    metadata: dict[str, Any] | None,
) -> BillingPaymentIntent:
    """Open the payment page and save the attempt.

    A duplicate reference means another request got there first, so this one waits
    for that checkout instead of failing. Other gateway errors are recorded before
    they are raised.
    """

    api_base = getattr(settings, "PUBLIC_API_BASE_URL", "") or ""
    callback_url = f"{api_base.rstrip('/')}{gateway.callback_path}" if api_base else ""
    organisation = charge.organisation

    try:
        session = await gateway.initialize_checkout(
            email=email or getattr(settings, "DEFAULT_FROM_EMAIL", "no-reply@kora.cx"),
            amount_cents=charge.amount_cents,
            reference=charge.reference,
            currency=charge.currency,
            callback_url=callback_url,
            metadata={
                "lago_invoice_id": charge.lago_invoice_id,
                "organisation_id": str(organisation.id) if organisation else "",
                **(metadata or {}),
            },
        )
    except PaymentGatewayNotConfiguredError as exc:
        raise ServiceUnavailableError(
            "Payments are not configured on this deployment."
        ) from exc
    except PaymentGatewayError as exc:
        if exc.is_duplicate_reference:
            return await _await_concurrent_checkout(charge, gateway, exc)

        error = await _record_failed_checkout(charge, gateway, exc)
        raise error from exc

    return await _save_intent(
        charge,
        gateway=gateway.name,
        status=BillingPaymentIntent.Status.PENDING,
        provider_payload=session.raw or {},
        authorization_url=session.authorization_url,
    )


async def _await_concurrent_checkout(
    charge: InvoiceCharge, gateway: PaymentGateway, exc: PaymentGatewayError
) -> BillingPaymentIntent:
    """A concurrent webhook/request may have initialized this invoice first."""

    for _ in range(10):
        existing = await BillingPaymentIntent.objects.filter(
            reference=charge.reference
        ).afirst()
        if existing is not None and existing.authorization_url:
            return existing

        await asyncio.sleep(0.1)

    await _save_intent(
        charge,
        gateway=gateway.name,
        status=BillingPaymentIntent.Status.CREATED,
        provider_payload={
            "checkout_initialization": {
                "provider": gateway.name,
                "status": "duplicate_reference",
            }
        },
    )

    raise ServiceUnavailableError(
        "Another checkout is still being created. Refresh before retrying."
    ) from exc


async def _record_failed_checkout(
    charge: InvoiceCharge, gateway: PaymentGateway, exc: PaymentGatewayError
) -> ServiceUnavailableError | ValidationError:
    """Record the refused checkout; returns the error to show the customer.

    A 4xx is a definite refusal (FAILED). Anything else may still have gone
    through, so the intent stays CREATED until it is reconciled.
    """

    refused = exc.status_code is not None and 400 <= exc.status_code < 500
    await _save_intent(
        charge,
        gateway=gateway.name,
        status=(
            BillingPaymentIntent.Status.FAILED
            if refused
            else BillingPaymentIntent.Status.CREATED
        ),
        provider_payload={
            "checkout_initialization": {
                "provider": gateway.name,
                "status_code": exc.status_code,
            }
        },
    )

    logger.warning(
        "Payment checkout initialization failed reference=%s status=%s",
        charge.reference,
        exc.status_code,
    )

    if exc.status_code == 400 and "email" in exc.provider_message.casefold():
        return ValidationError(
            "The payment provider rejected the billing email. "
            "Update it in Organisation settings and try again."
        )

    if not refused:
        return ServiceUnavailableError(
            "Checkout status is being reconciled. Refresh before retrying."
        )

    return ServiceUnavailableError(
        "The payment provider could not start checkout. Check billing details "
        "and try again."
    )


def _is_credit_invoice(invoice: dict[str, Any]) -> bool:
    return is_credit_type(invoice) or bool(wallet_transaction_fees(invoice))


async def open_subscription_intents(
    *, organisation_id, subscription_external_id: str
) -> list[BillingPaymentIntent]:
    """Unpaid invoice checkouts for one subscription, newest first."""

    intents = BillingPaymentIntent.objects.filter(
        organisation_id=organisation_id,
        purpose=BillingPaymentIntent.Purpose.INVOICE,
        status__in=[
            BillingPaymentIntent.Status.CREATED,
            BillingPaymentIntent.Status.PENDING,
        ],
    ).order_by("-created_at")
    return [
        intent
        async for intent in intents
        if subscription_external_id in intent.subscription_external_ids
    ]


async def _billed_subscriptions(
    client: LagoClient, invoice: dict[str, Any]
) -> list[str] | None:
    """Subscriptions an invoice bills, or None when it cannot be read.

    Lago's invoice list names none, so the invoice itself is fetched.
    """

    external_ids = subscription_external_ids(invoice)
    if external_ids:
        return external_ids

    try:
        response = await client.get_invoice(lago_invoice_id=invoice_id(invoice))
    except Exception:  # noqa: BLE001
        logger.info("Lago get_invoice failed for invoice %s", invoice_id(invoice))
        return None

    return subscription_external_ids(response.get("invoice") or response)


async def resolve_subscription_invoice(
    *,
    external_customer_id: str,
    subscription_external_id: str,
    client: LagoClient | None = None,
    attempts: int = 10,
    delay_seconds: float = 0.4,
) -> dict[str, Any] | None:
    """Poll Lago until the subscription invoice for a plan change appears."""

    if not external_customer_id or not subscription_external_id:
        return None
    if client is None and not lago_configured():
        return None

    async with lago_session(client, LagoClient) as lago:
        for attempt in range(max(1, attempts)):
            try:
                listed = await lago.list_invoices(
                    external_customer_id=external_customer_id,
                    payment_status="pending",
                    per_page=10,
                )
            except Exception:  # noqa: BLE001
                logger.info(
                    "Lago list_invoices failed while waiting for subscription %s",
                    subscription_external_id,
                )
                listed = {}

            raw_invoices = listed.get("invoices") if isinstance(listed, dict) else None
            invoices = [
                inv
                for inv in (raw_invoices or [])
                if isinstance(inv, dict) and not _is_credit_invoice(inv)
            ]

            unnamed = []
            for invoice in sorted(invoices, key=invoice_age, reverse=True):
                external_ids = await _billed_subscriptions(lago, invoice)
                if external_ids is None:
                    continue
                if subscription_external_id in external_ids:
                    return invoice

                kind = invoice.get("invoice_type") or "subscription"
                if not external_ids and kind == "subscription":
                    unnamed.append(invoice)

            # A fresh subscription invoice may not name its subscription yet; once
            # polling is nearly exhausted, take the newest one that names none.
            # One billing another subscription is never taken.
            if unnamed and attempt == attempts - 1:
                return unnamed[0]

            await asyncio.sleep(delay_seconds)

    return None


def _direct_subscription_invoice_id(subscription_external_id: str) -> str:
    digest = hashlib.sha256(subscription_external_id.encode("utf-8")).hexdigest()[:32]
    return f"{DIRECT_INVOICE_PREFIX}{digest}"[:64]


async def _direct_subscription_checkout(
    *,
    organisation: Organisation,
    link: BillingCustomerLink,
    subscription_external_id: str,
) -> BillingPaymentIntent:
    """Paystack checkout from Kora catalog amounts when Lago has no invoice.

    Free Forever / pay-in-arrears plans often never emit a pending subscription
    invoice, which previously left upgrades stuck on awaiting_payment.
    """

    spec = plan_for_code(link.pending_plan_code or link.plan_code)
    seat_charges = await seat_charges_for_organisation(
        organisation_id=organisation.id, plan_code=spec.code
    )
    amount_cents = int(spec.workspace_amount_cents) + int(
        seat_charges.get("amount_cents") or 0
    )
    email = getattr(organisation, "billing_email", "") or ""

    return await start_invoice_checkout(
        lago_invoice_id=_direct_subscription_invoice_id(subscription_external_id),
        amount_cents=amount_cents,
        currency=link.currency or "NGN",
        email=email or getattr(settings, "DEFAULT_FROM_EMAIL", "no-reply@kora.cx"),
        organisation=organisation,
        purpose=BillingPaymentIntent.Purpose.INVOICE,
        intent_payload={
            **BillingPaymentIntent.subscription_payload([subscription_external_id]),
            "kora_direct_subscription_checkout": True,
            "kora_workspace_amount_cents": spec.workspace_amount_cents,
            "kora_seat_charges": seat_charges,
        },
    )


async def ensure_subscription_checkout(
    *,
    organisation: Organisation,
    link: BillingCustomerLink,
    client: LagoClient | None = None,
) -> BillingPaymentIntent | None:
    """Create Paystack checkout for a pending plan change.

    Prefer a real Lago invoice when one appears; otherwise charge workspace +
    seats from the Kora catalog so Free Forever upgrades are not blocked.
    """

    subscription_external_id = link.pending_subscription_external_id
    if not subscription_external_id or link.pending_change_status != "awaiting_payment":
        return None

    for intent in await open_subscription_intents(
        organisation_id=organisation.id,
        subscription_external_id=subscription_external_id,
    ):
        if intent.authorization_url:
            return intent

    invoice = await resolve_subscription_invoice(
        external_customer_id=link.external_customer_id,
        subscription_external_id=subscription_external_id,
        client=client,
        attempts=3,
        delay_seconds=0.35,
    )

    seat_charges = await seat_charges_for_organisation(
        organisation_id=organisation.id,
        plan_code=link.pending_plan_code or link.plan_code,
    )
    email = getattr(organisation, "billing_email", "") or ""

    if invoice is not None:
        return await checkout_from_invoice_dict(
            invoice=invoice,
            link=link,
            organisation=organisation,
            email=email,
            purpose=BillingPaymentIntent.Purpose.INVOICE,
            intent_payload=BillingPaymentIntent.subscription_payload(
                [subscription_external_id]
            ),
            seat_charges=seat_charges,
        )

    logger.info(
        "No Lago subscription invoice for %s; starting direct Paystack checkout",
        subscription_external_id,
    )

    return await _direct_subscription_checkout(
        organisation=organisation,
        link=link,
        subscription_external_id=subscription_external_id,
    )


async def _top_up_invoice_if_ours(
    client: LagoClient, listed: dict[str, Any], *, wallet_transaction_id: str
) -> dict[str, Any] | None:
    """The listed invoice read in full, if it bills this wallet top-up.

    Lago's invoice list names no fees, so the invoice itself is fetched.
    """

    if listed.get("invoice_type") not in (None, "", "credit"):
        return None

    try:
        response = await client.get_invoice(lago_invoice_id=invoice_id(listed))
    except Exception:  # noqa: BLE001
        logger.info("Lago get_invoice failed for invoice %s", invoice_id(listed))
        return None

    invoice = response.get("invoice") or response
    fees = wallet_transaction_fees(invoice)
    billed = {str(fee["item"].get("lago_item_id") or "") for fee in fees} - {""}
    another_top_up = billed and wallet_transaction_id not in billed
    if not fees or (wallet_transaction_id and another_top_up):
        return None

    return invoice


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
    back to the newest pending credit invoice. A subscription invoice, or one
    for another transaction (an abandoned top-up), is never taken.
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
            # wallet transaction. Only search the pending invoices once polling
            # has had a chance.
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
                for candidate in sorted(invoices, key=invoice_age, reverse=True):
                    invoice = await _top_up_invoice_if_ours(
                        client, candidate, wallet_transaction_id=tx_id
                    )
                    if invoice is not None:
                        return invoice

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
    seat_charges: dict[str, Any] | None = None,
    organisation: Organisation | None = None,
) -> BillingPaymentIntent | None:
    """Start a checkout from an invoice exactly as Lago sent it.

    Returns nothing when the invoice has no id. Seat charges are added to the total
    and kept with the payment, so the amount can be explained later.
    """

    lago_id = invoice_id(invoice)
    if not lago_id:
        return None

    amount_cents = invoice_total_cents(invoice)
    payload = dict(intent_payload or {})

    if seat_charges and int(seat_charges.get("amount_cents") or 0) > 0:
        amount_cents += int(seat_charges["amount_cents"])
        payload["kora_seat_charges"] = seat_charges

    currency = str(invoice.get("currency") or (link.currency if link else "NGN"))
    org = organisation
    if org is None and link is not None and link.organisation_id:
        # Never touch link.organisation in async code (sync ORM fetch).
        org = await Organisation.objects.filter(id=link.organisation_id).afirst()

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
        intent_payload=payload or None,
    )
