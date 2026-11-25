"""Console top-up: Lago wallet TX → Paystack checkout; credits on confirmation."""

import logging

from django.conf import settings

from apps.billing.lago_client import (
    LagoClient,
    extract_wallet_transaction_id,
    lago_configured,
)
from apps.billing.models import (
    BillingCustomerLink,
    BillingPaymentIntent,
    OrgCreditWallet,
)
from apps.billing.payment_gateways.paystack.client import paystack_configured
from apps.billing.services.checkout import (
    checkout_from_invoice_dict,
    resolve_pending_invoice_for_customer,
)
from apps.billing.services.credits import credits_snapshot, top_up_credits
from apps.billing.services.provision import ensure_billing_link
from apps.common.exceptions import ServiceUnavailableError, ValidationError
from apps.organisations.models import Organisation

logger = logging.getLogger(__name__)


async def request_top_up(
    *,
    organisation: Organisation,
    amount: int,
    idempotency_key: str,
    email: str = "",
) -> dict:
    """Start a paid top-up and return a Paystack checkout URL.

    Billing is linked to Lago automatically (at signup, and here as a
    fallback), so the console never asks the customer to provision it. Credits
    land on OrgCreditWallet via the ``wallet_transaction`` webhook after the
    payment confirms.
    """

    if amount <= 0:
        raise ValidationError("Top-up amount must be positive.")
    if not lago_configured():
        raise ValidationError(
            "Payments are not configured for this workspace yet. Contact support."
        )
    if not paystack_configured():
        raise ServiceUnavailableError(
            "Paystack is not configured for this workspace. Contact support."
        )

    billing_email = (email or getattr(organisation, "billing_email", "") or "").strip()
    if not billing_email:
        raise ValidationError(
            "Add a billing email in Organisation settings before topping up."
        )

    link = await ensure_billing_link(organisation=organisation)
    intent_payload = _top_up_intent_payload(
        amount=amount,
        wallet_transaction_id="",
    )
    existing = await BillingPaymentIntent.objects.filter(
        organisation=organisation,
        purpose=BillingPaymentIntent.Purpose.WALLET_TOP_UP,
        idempotency_key=idempotency_key,
    ).afirst()

    if existing is not None:
        prior_top_up = (existing.provider_payload or {}).get("kora_wallet_top_up", {})
        if int(prior_top_up.get("credits") or 0) != amount:
            raise ValidationError(
                "This top-up request key was already used with a different amount."
            )
        if existing.status == BillingPaymentIntent.Status.SUCCEEDED:
            await _ensure_top_up_credits(
                organisation=organisation,
                intent=existing,
            )
            return await _top_up_snapshot(
                organisation=organisation,
                intent=existing,
                amount=amount,
            )
        if existing.status == BillingPaymentIntent.Status.PENDING:
            if not existing.authorization_url:
                raise ServiceUnavailableError(
                    "Checkout status is being reconciled. Refresh before retrying."
                )
            return await _top_up_snapshot(
                organisation=organisation,
                intent=existing,
                amount=amount,
            )
        if existing.status == BillingPaymentIntent.Status.CREATED:
            raise ServiceUnavailableError(
                "Checkout status is being reconciled. Refresh before retrying."
            )

        async with LagoClient() as client:
            invoice_response = await client.get_invoice(
                lago_invoice_id=existing.lago_invoice_id
            )
        invoice = invoice_response.get("invoice") or invoice_response
        wallet_transaction_id = str(
            prior_top_up.get("lago_wallet_transaction_id") or ""
        )
        intent_payload = _top_up_intent_payload(
            amount=amount,
            wallet_transaction_id=wallet_transaction_id,
        )
    else:
        async with LagoClient() as client:
            tx_response = await client.create_wallet_transaction(
                wallet_id=link.lago_wallet_id,
                paid_credits=str(amount),
                invoice_requires_successful_payment=True,
                metadata=[
                    {"key": "idempotency_key", "value": idempotency_key},
                    {"key": "organisation_id", "value": str(organisation.id)},
                ],
            )

        wallet_transaction_id = extract_wallet_transaction_id(tx_response)
        intent_payload = _top_up_intent_payload(
            amount=amount,
            wallet_transaction_id=wallet_transaction_id,
        )
        invoice = await resolve_pending_invoice_for_customer(
            external_customer_id=link.external_customer_id,
            wallet_tx_response=tx_response,
            wallet_transaction_id=wallet_transaction_id,
        )
        if invoice is None:
            raise ServiceUnavailableError(
                "Lago has not created the top-up invoice yet. Wait and refresh before "
                "trying again."
            )

    intent = await checkout_from_invoice_dict(
        invoice=invoice,
        link=link,
        organisation=organisation,
        email=billing_email,
        purpose=BillingPaymentIntent.Purpose.WALLET_TOP_UP,
        idempotency_key=idempotency_key,
        intent_payload=intent_payload,
    )
    if intent is None:
        raise ServiceUnavailableError(
            "Lago did not return a payable invoice. Refresh before trying again."
        )

    intent.purpose = BillingPaymentIntent.Purpose.WALLET_TOP_UP
    intent.idempotency_key = idempotency_key
    intent.provider_payload = {
        **(intent.provider_payload or {}),
        **intent_payload,
    }
    await intent.asave(
        update_fields=["purpose", "idempotency_key", "provider_payload", "updated_at"]
    )
    await intent.arefresh_from_db()
    if intent.status == BillingPaymentIntent.Status.SUCCEEDED:
        await _ensure_top_up_credits(organisation=organisation, intent=intent)

    return await _top_up_snapshot(
        organisation=organisation,
        intent=intent,
        amount=amount,
    )


def _top_up_intent_payload(*, amount: int, wallet_transaction_id: str) -> dict:
    return {
        "kora_wallet_top_up": {
            "credits": amount,
            "lago_wallet_transaction_id": wallet_transaction_id,
        }
    }


async def _ensure_top_up_credits(
    *, organisation: Organisation, intent: BillingPaymentIntent
) -> None:
    top_up = (intent.provider_payload or {}).get("kora_wallet_top_up") or {}
    amount = top_up.get("credits")
    wallet_transaction_id = top_up.get("lago_wallet_transaction_id")
    if (
        isinstance(amount, int)
        and amount > 0
        and isinstance(wallet_transaction_id, str)
        and wallet_transaction_id
    ):
        await top_up_credits(
            organisation=organisation,
            amount=amount,
            idempotency_key=f"lago:{wallet_transaction_id}",
            metadata={
                "source": "paystack_payment",
                "lago_tx_id": wallet_transaction_id,
                "payment_reference": intent.reference,
            },
        )
    else:
        logger.warning(
            "Paystack top-up succeeded before Lago transaction was linked reference=%s",
            intent.reference,
        )


async def _top_up_snapshot(
    *, organisation: Organisation, intent: BillingPaymentIntent, amount: int
) -> dict:
    snap = await credits_snapshot(organisation=organisation)
    succeeded = intent.status == BillingPaymentIntent.Status.SUCCEEDED
    snap["pending_lago_top_up"] = not succeeded
    snap["checkout_url"] = intent.authorization_url or None
    snap["payment_reference"] = intent.reference
    snap["top_up_credits"] = amount
    snap["top_up_amount_cents"] = intent.amount_cents
    snap["top_up_currency"] = intent.currency
    snap["message"] = (
        "Payment confirmed. Credits have been added to your wallet."
        if succeeded
        else (
            "Redirecting to Paystack to complete payment."
            if intent.authorization_url
            else "Top-up is waiting for payment confirmation."
        )
    )
    return snap


async def billing_status(*, organisation: Organisation) -> dict:
    link = await BillingCustomerLink.objects.filter(organisation=organisation).afirst()
    wallet = await OrgCreditWallet.objects.filter(organisation=organisation).afirst()
    return {
        "lago_configured": lago_configured(),
        "lago_linked": bool(link and link.lago_wallet_id),
        "external_customer_id": link.external_customer_id if link else None,
        "currency": (
            link.currency if link else getattr(settings, "LAGO_DEFAULT_CURRENCY", "NGN")
        ),
        "balance": wallet.balance if wallet else 0,
    }
