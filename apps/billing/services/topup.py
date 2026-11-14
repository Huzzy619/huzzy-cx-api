"""Console top-up: Lago wallet TX when linked; DEBUG grant otherwise."""

from __future__ import annotations

from django.conf import settings

from apps.billing.lago_client import LagoClient, lago_configured
from apps.billing.models import (
    BillingCustomerLink,
    BillingPaymentIntent,
    CreditLedgerEntry,
    OrgCreditWallet,
)
from apps.billing.services.checkout import (
    checkout_from_invoice_dict,
    resolve_pending_invoice_for_customer,
)
from apps.billing.services.credits import credits_snapshot, top_up_credits
from apps.billing.services.provision import get_billing_link
from apps.common.exceptions import ValidationError
from apps.organisations.models import Organisation


async def request_top_up(
    *,
    organisation: Organisation,
    amount: int,
    idempotency_key: str,
) -> dict:
    """Start a commercial top-up or grant credits in DEBUG.

    When a Lago billing link exists, creates a paid wallet transaction and
    starts Paystack checkout for the resulting invoice. Credits land on
    OrgCreditWallet via ``wallet_transaction`` webhook after payment confirms.
    """

    if amount <= 0:
        raise ValidationError("Top-up amount must be positive.")

    link = await get_billing_link(organisation=organisation)
    if link is not None and link.lago_wallet_id and lago_configured():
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

        invoice = await resolve_pending_invoice_for_customer(
            external_customer_id=link.external_customer_id,
            wallet_tx_response=tx_response,
        )
        checkout_url = ""
        payment_reference = ""
        if invoice is not None:
            intent = await checkout_from_invoice_dict(
                invoice=invoice,
                link=link,
                email=getattr(organisation, "billing_email", "") or "",
                purpose=BillingPaymentIntent.Purpose.WALLET_TOP_UP,
                idempotency_key=idempotency_key,
            )
            if intent is not None:
                checkout_url = intent.authorization_url
                payment_reference = intent.reference

        snap = await credits_snapshot(organisation=organisation)
        snap["pending_lago_top_up"] = True
        snap["checkout_url"] = checkout_url or None
        snap["payment_reference"] = payment_reference or None
        snap["message"] = (
            "Top-up submitted to Lago. Complete Paystack checkout to confirm payment."
            if checkout_url
            else "Top-up submitted to Lago. Credits appear after payment confirmation."
        )
        return snap

    if not getattr(settings, "DEBUG", False):
        raise ValidationError(
            "Lago billing is not linked for this workspace. "
            "Provision billing or enable DEBUG for local grants."
        )

    await top_up_credits(
        organisation=organisation,
        amount=amount,
        idempotency_key=idempotency_key,
        reason=CreditLedgerEntry.Reason.GRANT,
        metadata={"source": "console_dev_grant"},
    )
    snap = await credits_snapshot(organisation=organisation)
    snap["pending_lago_top_up"] = False
    snap["checkout_url"] = None
    snap["payment_reference"] = None
    return snap


async def billing_status(*, organisation: Organisation) -> dict:
    link = await BillingCustomerLink.objects.filter(organisation=organisation).afirst()
    wallet = await OrgCreditWallet.objects.filter(organisation=organisation).afirst()
    return {
        "lago_configured": lago_configured(),
        "lago_linked": bool(link and link.lago_wallet_id),
        "external_customer_id": link.external_customer_id if link else None,
        "currency": link.currency
        if link
        else getattr(settings, "LAGO_DEFAULT_CURRENCY", "NGN"),
        "balance": wallet.balance if wallet else 0,
        "dev_grant_allowed": bool(getattr(settings, "DEBUG", False)),
    }
