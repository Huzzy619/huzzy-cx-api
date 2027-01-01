"""The payment return address (browser redirect back to the billing page)."""

from unittest.mock import patch

import pytest
from django.test import AsyncClient, override_settings

from apps.billing.models import BillingPaymentIntent, CreditLedgerEntry, OrgCreditWallet
from apps.billing.payment_gateways.base import VerifiedTransaction
from testkit.billing import fake_gateway

pytestmark = pytest.mark.integration

RETURN_URL = "/api/v1/billing/payments/return"


@pytest.mark.django_db
@override_settings(FRONTEND_URL="https://console.example")
async def test_paystack_callback_redirects_to_the_billing_page():
    response = await AsyncClient().get(
        RETURN_URL,
        {"reference": "inv-inv-1"},
    )
    assert response.status_code == 302
    assert response.headers["Location"] == (
        "https://console.example/app/settings/billing"
        "?checkout=return&reference=inv-inv-1"
    )


@pytest.mark.django_db
@override_settings(FRONTEND_URL="https://console.example")
async def test_paystack_callback_accepts_trxref_and_no_reference():
    with_ref = await AsyncClient().get(RETURN_URL, {"trxref": "trx-9"})
    assert with_ref.headers["Location"].endswith(
        "/app/settings/billing?checkout=return&reference=trx-9"
    )

    without_ref = await AsyncClient().get(RETURN_URL)
    assert without_ref.headers["Location"].endswith(
        "/app/settings/billing?checkout=return"
    )


@pytest.mark.django_db
@override_settings(FRONTEND_URL="")
async def test_paystack_callback_falls_back_to_a_relative_redirect():
    response = await AsyncClient().get(RETURN_URL)
    assert response.status_code == 302
    assert response.headers["Location"] == "/app/settings/billing?checkout=return"


@pytest.mark.django_db
@override_settings(
    FRONTEND_URL="https://console.example",
    LAGO_API_URL="",
    LAGO_API_KEY="",
)
async def test_paystack_callback_verifies_and_settles_top_up_once(organisation):
    reference = "lago-inv-callback-top-up"
    await BillingPaymentIntent.objects.acreate(
        organisation=organisation,
        purpose=BillingPaymentIntent.Purpose.WALLET_TOP_UP,
        lago_invoice_id="callback-invoice",
        reference=reference,
        amount_cents=10_000,
        currency="NGN",
        status=BillingPaymentIntent.Status.PENDING,
        provider_payload={
            "kora_wallet_top_up": {
                "credits": 100,
                "lago_wallet_transaction_id": "callback-wallet-tx",
            }
        },
    )

    gateway = fake_gateway(
        VerifiedTransaction(
            reference=reference,
            status="success",
            amount_cents=10_000,
            currency="NGN",
            raw={"status": True},
        )
    )

    with patch(
        "apps.billing.services.paystack.webhooks.get_gateway",
        return_value=gateway,
    ):
        response = await AsyncClient().get(
            RETURN_URL,
            {"reference": reference},
        )
        replay = await AsyncClient().get(
            RETURN_URL,
            {"reference": reference},
        )

    assert response.status_code == 302
    assert replay.status_code == 302
    intent = await BillingPaymentIntent.objects.aget(reference=reference)
    assert intent.status == BillingPaymentIntent.Status.SUCCEEDED
    wallet = await OrgCreditWallet.objects.aget(organisation=organisation)
    assert wallet.balance == 100

    assert (
        await CreditLedgerEntry.objects.filter(
            organisation=organisation,
            idempotency_key="lago:callback-wallet-tx",
        ).acount()
        == 1
    )

    assert gateway.verify_transaction.await_count == 1


@pytest.mark.django_db
@override_settings(FRONTEND_URL="https://console.example")
async def test_checkouts_started_before_the_rename_still_return_to_billing():
    response = await AsyncClient().get(
        "/api/v1/billing/paystack/callback", {"reference": "lago-inv-inv-1"}
    )
    assert response.status_code == 302
    assert response.headers["Location"].endswith(
        "/app/settings/billing?checkout=return&reference=lago-inv-inv-1"
    )


async def test_the_return_address_names_no_payment_provider():
    from apps.billing.payment_gateways.paystack.client import PaystackGateway

    assert "paystack" not in PaystackGateway.callback_path
