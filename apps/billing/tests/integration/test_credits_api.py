"""Billing endpoints, and wallet locking under concurrent debits."""

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from asgiref.sync import async_to_sync
from django.db import connections
from django.test import override_settings

from apps.billing.lago_client import LagoUnavailableError
from apps.billing.models import (
    BillingCustomerLink,
    BillingPaymentIntent,
    CreditLedgerEntry,
    OrgCreditWallet,
)
from apps.billing.payment_gateways.base import CheckoutSession
from apps.billing.services.wallet.credits import hold_credits, top_up_credits
from apps.common.exceptions import InsufficientCreditsError
from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.billing import fake_lago_client
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = pytest.mark.integration


async def _member(organisation, role) -> AuthenticatedTestAsyncClient:
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    client = AuthenticatedTestAsyncClient()

    async def call(method: str, path: str, **params):
        return await client.request(
            method,
            f"/api/v1/{organisation.id}/billing{path}",
            user_id=user.pk,
            organisation_id=organisation.id,
            role=role,
            membership_id=membership.pk,
            **params,
        )

    return call


@pytest.mark.django_db
async def test_owner_reads_credits_and_status(organisation):
    await top_up_credits(organisation=organisation, amount=30, idempotency_key="g")
    call = await _member(organisation, OrganisationMembership.Role.OWNER)

    credits = await call("GET", "/credits")
    assert credits.status_code == 200, credits.content
    assert credits.json()["balance"] == 30
    assert credits.json()["billing_linked"] is False

    status = await call("GET", "/status")
    assert status.status_code == 200
    assert status.json()["balance"] == 30


@pytest.mark.django_db
async def test_owner_reads_credit_ledger(organisation):
    await top_up_credits(
        organisation=organisation, amount=100, idempotency_key="ledger-top"
    )

    await hold_credits(
        reason=CreditLedgerEntry.Reason.CLOUD_SIM_HOLD,
        organisation=organisation,
        amount=25,
        idempotency_key="ledger-hold",
        ref_type="cloud_sim",
        ref_id="run-1",
    )

    call = await _member(organisation, OrganisationMembership.Role.OWNER)

    response = await call("GET", "/credits/ledger")
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["count"] == 2
    assert len(body["items"]) == 2
    assert body["items"][0]["reason"] == CreditLedgerEntry.Reason.CLOUD_SIM_HOLD
    assert body["items"][0]["direction"] == "debit"
    assert body["items"][0]["delta"] == -25
    assert body["items"][0]["balance_after"] == 75
    assert body["items"][1]["reason"] == CreditLedgerEntry.Reason.TOP_UP
    assert body["items"][1]["direction"] == "credit"
    assert body["items"][1]["reason_label"] == "Top up"

    credits_only = await call("GET", "/credits/ledger?direction=credit")
    assert credits_only.status_code == 200
    assert credits_only.json()["count"] == 1
    assert credits_only.json()["items"][0]["reason"] == CreditLedgerEntry.Reason.TOP_UP

    agent = await _member(organisation, OrganisationMembership.Role.AGENT)
    assert (await agent("GET", "/credits/ledger")).status_code == 403


@pytest.mark.django_db
@override_settings(
    DEBUG=True,
    LAGO_API_URL="http://lago.test",
    LAGO_API_KEY="key",
    PAYSTACK_SECRET_KEY="sk_test_secret",
)
async def test_top_up_returns_gateway_checkout_after_auto_provision(organisation):
    """No manual link: the first top-up provisions Lago, then returns checkout."""

    lago = fake_lago_client(
        create_customer={"customer": {"lago_id": "cust-1"}},
        create_subscription={"subscription": {"lago_id": "sub-1"}},
        create_wallet={"wallet": {"lago_id": "wallet-auto"}},
        create_wallet_transaction={
            "wallet_transactions": [{"lago_id": "tx-1", "lago_invoice_id": "inv-auto"}]
        },
        get_invoice={
            "invoice": {
                "lago_id": "inv-auto",
                "total_amount_cents": 10_000,
                "currency": "NGN",
            }
        },
    )

    call = await _member(organisation, OrganisationMembership.Role.OWNER)
    gateway = MagicMock()
    gateway.name = "paystack"
    gateway.initialize_checkout = AsyncMock(
        return_value=CheckoutSession(
            reference="inv-inv-auto",
            authorization_url="https://checkout.paystack.com/auto",
        )
    )
    with (
        patch("apps.billing.services.lago.provision.LagoClient", return_value=lago),
        patch("apps.billing.services.wallet.topup.LagoClient", return_value=lago),
        patch("apps.billing.services.paystack.checkout.LagoClient", return_value=lago),
        patch(
            "apps.billing.services.paystack.checkout.get_gateway", return_value=gateway
        ),
    ):
        response = await call(
            "POST", "/credits/top-up", json={"amount": 40, "idempotency_key": "auto-1"}
        )

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["payments_configured"] is True
    assert body["billing_linked"] is True
    # Responses never name the billing provider.
    assert not [key for key in body if "lago" in key]
    assert body["checkout_url"]
    assert body["payment_reference"] == "inv-inv-auto"
    assert body["top_up_amount_cents"] == 10_000
    assert body["top_up_currency"] == "NGN"
    assert await BillingCustomerLink.objects.filter(
        organisation=organisation, lago_wallet_id="wallet-auto"
    ).aexists()


@pytest.mark.django_db
@override_settings(
    LAGO_API_URL="http://lago.test",
    LAGO_API_KEY="key",
    PAYSTACK_SECRET_KEY="sk_test_secret",
)
async def test_top_up_maps_lago_outage_to_503(organisation):
    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        lago_wallet_id="wallet-1",
        currency="NGN",
    )

    lago = fake_lago_client()
    lago.create_wallet_transaction.side_effect = LagoUnavailableError(
        "Billing service is unreachable. Try again shortly."
    )
    call = await _member(organisation, OrganisationMembership.Role.OWNER)

    with patch("apps.billing.services.wallet.topup.LagoClient", return_value=lago):
        response = await call(
            "POST", "/credits/top-up", json={"amount": 40, "idempotency_key": "down-1"}
        )

    assert response.status_code == 503
    assert "unreachable" in response.json()["detail"].lower()


@pytest.mark.django_db
@override_settings(DEBUG=False, LAGO_API_URL="", LAGO_API_KEY="")
async def test_top_up_without_lago_is_a_client_error(organisation):
    call = await _member(organisation, OrganisationMembership.Role.OWNER)
    response = await call(
        "POST", "/credits/top-up", json={"amount": 40, "idempotency_key": "dev-1"}
    )
    assert response.status_code == 400


@pytest.mark.django_db
async def test_manual_lago_provisioning_endpoint_is_gone(organisation):
    from django.test import AsyncClient

    response = await AsyncClient().post(
        f"/api/v1/{organisation.id}/billing/provision",
        data="{}",
        content_type="application/json",
    )

    assert response.status_code == 404


@pytest.mark.django_db
async def test_roles_without_billing_permissions_are_refused(organisation):
    agent = await _member(organisation, OrganisationMembership.Role.AGENT)
    assert (await agent("GET", "/credits")).status_code == 403

    admin = await _member(organisation, OrganisationMembership.Role.ADMIN)
    assert (await admin("GET", "/credits")).status_code == 200
    refused = await admin(
        "POST", "/credits/top-up", json={"amount": 5, "idempotency_key": "x"}
    )
    assert refused.status_code == 403


@pytest.mark.django_db
@override_settings(LAGO_API_URL="", LAGO_API_KEY="")
async def test_finance_can_read_and_reach_top_up_billing_logic(organisation):
    finance = await _member(organisation, OrganisationMembership.Role.FINANCE_APPROVER)
    assert (await finance("GET", "/credits")).status_code == 200

    response = await finance(
        "POST",
        "/credits/top-up",
        json={"amount": 5, "idempotency_key": "finance-top-up"},
    )

    assert response.status_code == 400
    assert "not configured" in response.json()["detail"].lower()


@pytest.mark.django_db
async def test_payment_status_is_limited_to_the_current_organisation(organisation):
    own_intent = await BillingPaymentIntent.objects.acreate(
        organisation=organisation,
        lago_invoice_id="own-invoice",
        reference="own-payment",
        amount_cents=1000,
        currency="NGN",
        provider_payload={
            "kora_wallet_top_up": {
                "credits": 10,
                "lago_wallet_transaction_id": "own-tx",
            }
        },
    )

    other = await factories.OrganisationFactory.create()
    foreign_intent = await BillingPaymentIntent.objects.acreate(
        organisation=other,
        lago_invoice_id="foreign-invoice",
        reference="foreign-payment",
        amount_cents=1000,
        currency="NGN",
    )

    owner = await _member(organisation, OrganisationMembership.Role.OWNER)

    own_status = await owner("GET", f"/payments/{own_intent.reference}")
    assert own_status.status_code == 200
    assert own_status.json()["status"] == BillingPaymentIntent.Status.CREATED
    assert own_status.json()["top_up_credits"] == 10

    foreign_status = await owner("GET", f"/payments/{foreign_intent.reference}")
    assert foreign_status.status_code == 404


@pytest.mark.django_db
async def test_foreign_organisation_path_is_hidden(organisation):
    other = await factories.OrganisationFactory.create()
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=other, user=user, role=OrganisationMembership.Role.OWNER
    )
    response = await AuthenticatedTestAsyncClient().get(
        f"/api/v1/{organisation.id}/billing/credits",
        user_id=user.pk,
        organisation_id=other.id,
        role=OrganisationMembership.Role.OWNER,
        membership_id=membership.pk,
    )

    assert response.status_code == 404


def _race(*calls) -> list[object]:
    barrier = threading.Barrier(len(calls))

    def run(call):
        barrier.wait()
        try:
            return call()
        except Exception as exc:  # noqa: BLE001
            return exc
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(run, calls))


def _hold(organisation, amount: int, key: str):
    return lambda: async_to_sync(hold_credits)(
        reason=CreditLedgerEntry.Reason.CLOUD_SIM_HOLD,
        organisation=organisation,
        amount=amount,
        idempotency_key=key,
        ref_type="cloud_simulation_run",
        ref_id=key,
    )


@pytest.mark.django_db(transaction=True)
def test_concurrent_debits_cannot_overdraw_the_wallet():
    organisation = async_to_sync(factories.OrganisationFactory.create)()
    async_to_sync(top_up_credits)(
        organisation=organisation, amount=100, idempotency_key="seed"
    )

    results = _race(_hold(organisation, 60, "a"), _hold(organisation, 60, "b"))

    held = [r for r in results if isinstance(r, CreditLedgerEntry)]
    refused = [r for r in results if isinstance(r, InsufficientCreditsError)]
    assert len(held) == 1 and len(refused) == 1, results
    assert OrgCreditWallet.objects.get(organisation=organisation).balance == 40


@pytest.mark.django_db(transaction=True)
def test_concurrent_holds_with_one_key_debit_once():
    organisation = async_to_sync(factories.OrganisationFactory.create)()
    async_to_sync(top_up_credits)(
        organisation=organisation, amount=100, idempotency_key="seed"
    )

    results = _race(_hold(organisation, 30, "same"), _hold(organisation, 30, "same"))

    assert all(isinstance(r, CreditLedgerEntry) for r in results), results
    assert results[0].pk == results[1].pk
    assert OrgCreditWallet.objects.get(organisation=organisation).balance == 70
