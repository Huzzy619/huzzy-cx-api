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
from apps.billing.payment_gateways import get_gateway
from apps.billing.services.lago.provision import ensure_billing_link
from apps.billing.services.paystack.checkout import (
    checkout_from_invoice_dict,
    resolve_pending_invoice_for_customer,
)
from apps.billing.services.wallet.credits import (
    credits_snapshot,
    paid_top_up_grant,
    top_up_credits,
)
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

    billing_email = _require_top_up_ready(
        organisation=organisation, amount=amount, email=email
    )
    link = await ensure_billing_link(organisation=organisation)

    existing = await BillingPaymentIntent.objects.filter(
        organisation=organisation,
        purpose=BillingPaymentIntent.Purpose.WALLET_TOP_UP,
        idempotency_key=idempotency_key,
    ).afirst()

    if existing is None:
        invoice, wallet_transaction_id = await _create_top_up_invoice(
            organisation=organisation,
            link=link,
            amount=amount,
            idempotency_key=idempotency_key,
        )
    else:
        if int(existing.top_up.get("credits") or 0) != amount:
            raise ValidationError(
                "This top-up request key was already used with a different amount."
            )

        # Only a failed checkout is started again.
        if existing.status in {
            BillingPaymentIntent.Status.SUCCEEDED,
            BillingPaymentIntent.Status.PENDING,
            BillingPaymentIntent.Status.CREATED,
        }:
            return await _resume_top_up(
                organisation=organisation, intent=existing, amount=amount
            )

        invoice = await _fetch_invoice(existing.lago_invoice_id)
        wallet_transaction_id = str(
            existing.top_up.get("lago_wallet_transaction_id") or ""
        )

    intent = await _checkout_top_up(
        organisation=organisation,
        link=link,
        invoice=invoice,
        email=billing_email,
        idempotency_key=idempotency_key,
        intent_payload=BillingPaymentIntent.top_up_payload(
            credits=amount, wallet_transaction_id=wallet_transaction_id
        ),
    )
    if intent.status == BillingPaymentIntent.Status.SUCCEEDED:
        await _ensure_top_up_credits(organisation=organisation, intent=intent)

    return await _top_up_snapshot(
        organisation=organisation,
        intent=intent,
        amount=amount,
    )


def _require_top_up_ready(
    *, organisation: Organisation, amount: int, email: str
) -> str:
    """Check a top-up can be paid for; returns the billing email to use."""

    if amount <= 0:
        raise ValidationError("Top-up amount must be positive.")

    if not lago_configured():
        raise ValidationError(
            "Payments are not configured for this workspace yet. Contact support."
        )

    if not get_gateway().is_configured():
        raise ServiceUnavailableError(
            "Payments are not configured for this workspace. Contact support."
        )

    billing_email = (email or getattr(organisation, "billing_email", "") or "").strip()
    if not billing_email:
        raise ValidationError(
            "Add a billing email in Organisation settings before topping up."
        )

    return billing_email


async def _resume_top_up(
    *, organisation: Organisation, intent: BillingPaymentIntent, amount: int
) -> dict:
    """Answer a repeated request for a top-up whose checkout already exists."""

    if intent.status == BillingPaymentIntent.Status.SUCCEEDED:
        await _ensure_top_up_credits(organisation=organisation, intent=intent)
    elif (
        intent.status == BillingPaymentIntent.Status.CREATED
        or not intent.authorization_url
    ):
        raise ServiceUnavailableError(
            "Checkout status is being reconciled. Refresh before retrying."
        )

    return await _top_up_snapshot(
        organisation=organisation, intent=intent, amount=amount
    )


async def _fetch_invoice(lago_invoice_id: str) -> dict:
    async with LagoClient() as client:
        response = await client.get_invoice(lago_invoice_id=lago_invoice_id)
    return response.get("invoice") or response


async def _create_top_up_invoice(
    *,
    organisation: Organisation,
    link: BillingCustomerLink,
    amount: int,
    idempotency_key: str,
) -> tuple[dict, str]:
    """Buy the credits in Lago; returns its invoice and wallet transaction id."""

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
    invoice = await resolve_pending_invoice_for_customer(
        external_customer_id=link.external_customer_id,
        wallet_tx_response=tx_response,
        wallet_transaction_id=wallet_transaction_id,
    )
    if invoice is None:
        raise ServiceUnavailableError(
            "The top-up invoice is still being prepared. Wait a moment, refresh, "
            "then try again."
        )

    return invoice, wallet_transaction_id


async def _checkout_top_up(
    *,
    organisation: Organisation,
    link: BillingCustomerLink,
    invoice: dict,
    email: str,
    idempotency_key: str,
    intent_payload: dict,
) -> BillingPaymentIntent:
    intent = await checkout_from_invoice_dict(
        invoice=invoice,
        link=link,
        organisation=organisation,
        email=email,
        purpose=BillingPaymentIntent.Purpose.WALLET_TOP_UP,
        idempotency_key=idempotency_key,
        intent_payload=intent_payload,
    )

    if intent is None:
        raise ServiceUnavailableError(
            "The invoice isn't ready for payment yet. Refresh before trying again."
        )

    # A reused intent may predate this request; make it this top-up.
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

    return intent


async def _ensure_top_up_credits(
    *, organisation: Organisation, intent: BillingPaymentIntent
) -> None:
    grant = paid_top_up_grant(intent)
    if grant is None:
        logger.warning(
            "Paystack top-up succeeded before Lago transaction was linked reference=%s",
            intent.reference,
        )
        return

    await top_up_credits(organisation=organisation, **grant)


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
            "Redirecting to secure checkout to complete payment."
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
