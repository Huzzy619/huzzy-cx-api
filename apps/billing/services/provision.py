"""Provision Lago customer / subscription / wallet for an organisation."""

from __future__ import annotations

import logging

from django.conf import settings

from apps.billing.lago_client import LagoAPIError, LagoClient, lago_configured
from apps.billing.models import BillingCustomerLink
from apps.common.db import atomic_core
from apps.common.exceptions import ValidationError
from apps.organisations.models import Organisation

logger = logging.getLogger(__name__)


def external_customer_id_for(organisation: Organisation) -> str:
    return f"org:{organisation.id}"


def external_subscription_id_for(organisation: Organisation) -> str:
    return f"org:{organisation.id}:default"


async def provision_organisation_billing(
    *,
    organisation: Organisation,
    currency: str | None = None,
    email: str = "",
    client: LagoClient | None = None,
) -> BillingCustomerLink:
    """Create or refresh Lago customer, subscription, and prepaid wallet.

    Lago calls are idempotent on the external ids, so they run first with no
    transaction open; the link row is saved afterwards in a short core.
    """

    if not lago_configured() and client is None:
        raise ValidationError(
            "Lago is not configured. Set LAGO_API_URL and LAGO_API_KEY."
        )

    existing = await get_billing_link(organisation=organisation)
    if existing is not None and existing.lago_wallet_id:
        return existing

    currency = (
        currency
        or (existing.currency if existing else None)
        or getattr(settings, "LAGO_DEFAULT_CURRENCY", "NGN")
    )
    plan_code = getattr(settings, "LAGO_PLAN_CODE", "kora_default")
    wallet_code = getattr(settings, "LAGO_WALLET_CODE", "kora_prepaid")
    rate_amount = str(getattr(settings, "LAGO_WALLET_RATE_AMOUNT", "1"))
    ext_customer = external_customer_id_for(organisation)
    ext_sub = external_subscription_id_for(organisation)

    owns = client is None
    client = client or LagoClient()
    try:
        customer_resp = await client.create_customer(
            external_id=ext_customer,
            name=organisation.name or ext_customer,
            email=email,
            currency=currency,
        )
        customer = customer_resp.get("customer") or {}

        try:
            sub_resp = await client.create_subscription(
                external_customer_id=ext_customer,
                plan_code=plan_code,
                external_id=ext_sub,
            )
        except LagoAPIError as exc:
            # Idempotent re-provision: subscription may already exist.
            if exc.status_code not in {422, 409}:
                raise
            logger.info("Lago subscription %s may already exist: %s", ext_sub, exc.body)
            sub_resp = {}
        subscription = sub_resp.get("subscription") or {}

        lago_wallet_id = existing.lago_wallet_id if existing else ""
        if not lago_wallet_id:
            wallet_resp = await client.create_wallet(
                external_customer_id=ext_customer,
                rate_amount=rate_amount,
                currency=currency,
                code=wallet_code,
                granted_credits="0",
            )
            wallet = wallet_resp.get("wallet") or {}
            lago_wallet_id = str(wallet.get("lago_id") or "")
    finally:
        if owns:
            await client.aclose()

    return await _save_link(
        organisation=organisation,
        external_customer_id=ext_customer,
        external_subscription_id=ext_sub,
        lago_customer_id=str(customer.get("lago_id") or ""),
        lago_subscription_id=str(subscription.get("lago_id") or ""),
        lago_wallet_id=lago_wallet_id,
        wallet_code=wallet_code,
        plan_code=plan_code,
        currency=currency,
    )


@atomic_core
def _save_link(
    *,
    organisation: Organisation,
    external_customer_id: str,
    external_subscription_id: str,
    lago_customer_id: str,
    lago_subscription_id: str,
    lago_wallet_id: str,
    wallet_code: str,
    plan_code: str,
    currency: str,
) -> BillingCustomerLink:
    link, created = BillingCustomerLink.objects.select_for_update().get_or_create(
        organisation=organisation,
        defaults={
            "external_customer_id": external_customer_id,
            "external_subscription_id": external_subscription_id,
            "lago_customer_id": lago_customer_id,
            "lago_subscription_id": lago_subscription_id,
            "lago_wallet_id": lago_wallet_id,
            "wallet_code": wallet_code,
            "plan_code": plan_code,
            "currency": currency,
            "profile": {
                "wallet_threshold": 100,
                "auto_recharge": False,
                "preferred_currency": currency,
            },
        },
    )
    if created:
        return link
    link.lago_customer_id = lago_customer_id or link.lago_customer_id
    link.lago_subscription_id = lago_subscription_id or link.lago_subscription_id
    link.lago_wallet_id = link.lago_wallet_id or lago_wallet_id
    link.wallet_code = wallet_code
    link.plan_code = plan_code
    link.currency = currency
    link.save()
    return link


async def get_billing_link(*, organisation: Organisation) -> BillingCustomerLink | None:
    return (
        await BillingCustomerLink.objects.select_related("organisation")
        .filter(organisation=organisation)
        .afirst()
    )
