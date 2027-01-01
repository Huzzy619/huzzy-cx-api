"""Paystack ↔ Lago checkout: gateway, webhook, idempotent paid path."""

import hashlib
import hmac
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import respx
from django.test import override_settings
from httpx import Response

from apps.billing.models import (
    BillingCustomerLink,
    BillingPaymentIntent,
    CreditLedgerEntry,
    OrgCreditWallet,
)
from apps.billing.payment_gateways.base import CheckoutSession, VerifiedTransaction
from apps.billing.payment_gateways.paystack.client import PaystackError, PaystackGateway
from apps.billing.services.lago.webhooks import handle_lago_webhook
from apps.billing.services.paystack.checkout import (
    resolve_pending_invoice_for_customer,
    resolve_subscription_invoice,
    start_invoice_checkout,
)
from apps.billing.services.paystack.webhooks import handle_paystack_webhook
from apps.billing.services.wallet.topup import request_top_up
from apps.common.exceptions import ServiceUnavailableError, ValidationError
from apps.common.models import ProviderLog
from apps.common.outbox import OutboxEvent
from testkit.billing import fake_gateway, fake_lago_client
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = pytest.mark.integration

PAYSTACK_WEBHOOK = "/api/v1/webhooks/paystack"


async def _intent(organisation, reference: str, **fields) -> BillingPaymentIntent:
    defaults = dict(
        organisation=organisation,
        gateway=BillingPaymentIntent.Gateway.PAYSTACK,
        purpose=BillingPaymentIntent.Purpose.WALLET_TOP_UP,
        lago_invoice_id=reference.removeprefix("lago-inv-"),
        reference=reference,
        amount_cents=2500,
        currency="NGN",
        status=BillingPaymentIntent.Status.PENDING,
        authorization_url="https://checkout.paystack.com/x",
    )

    defaults.update(fields)
    return await BillingPaymentIntent.objects.acreate(**defaults)


def _verified(
    reference: str,
    status: str = "success",
    amount_cents: int = 2500,
    currency: str = "NGN",
) -> VerifiedTransaction:
    return VerifiedTransaction(
        reference=reference,
        status=status,
        amount_cents=amount_cents,
        currency=currency,
        raw={"status": True},
    )


def _charge(reference: str, event: str = "charge.success") -> dict:
    return {"event": event, "data": {"reference": reference, "status": "success"}}


@pytest.mark.django_db
@pytest.mark.parametrize("debug", [True, False])
async def test_checkout_without_paystack_keys_is_an_error_not_a_fake(
    organisation, debug
):
    with override_settings(DEBUG=debug, PAYSTACK_SECRET_KEY=""):
        with pytest.raises(ServiceUnavailableError):
            await start_invoice_checkout(
                lago_invoice_id="inv-1",
                amount_cents=10_000,
                currency="NGN",
                email="ops@example.com",
                organisation=organisation,
                purpose=BillingPaymentIntent.Purpose.WALLET_TOP_UP,
                idempotency_key="k1",
            )

    assert not await BillingPaymentIntent.objects.filter(
        authorization_url__contains="stub"
    ).aexists()


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["initialize", "verify"])
async def test_the_gateway_never_invents_a_result(method):
    from apps.billing.payment_gateways.paystack.client import (
        PaystackGateway,
        PaystackNotConfiguredError,
    )

    with override_settings(DEBUG=True, PAYSTACK_SECRET_KEY=""):
        client = PaystackGateway()
        with pytest.raises(PaystackNotConfiguredError):
            if method == "initialize":
                await client.initialize_checkout(
                    email="a@example.com", amount_cents=100, reference="r"
                )
            else:
                await client.verify_transaction("r")


@pytest.mark.django_db
@override_settings(
    DEBUG=True,
    PAYSTACK_SECRET_KEY="sk_test_secret",
    LAGO_API_URL="",
    LAGO_API_KEY="",
    DEFAULT_FROM_EMAIL="no-reply@example.com",
)
async def test_invoice_created_webhook_starts_checkout(organisation):
    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        lago_wallet_id="w1",
        currency="NGN",
        plan_code="kora_default",
    )

    gateway = MagicMock()
    gateway.name = "paystack"
    gateway.initialize_checkout = AsyncMock(
        return_value=CheckoutSession(
            reference="inv-inv-42",
            authorization_url="https://checkout.paystack.com/inv-42",
        )
    )
    with patch(
        "apps.billing.services.paystack.checkout.get_gateway", return_value=gateway
    ):
        result = await handle_lago_webhook(
            {
                "webhook_type": "invoice.created",
                "invoice": {
                    "lago_id": "inv-42",
                    "external_customer_id": f"org:{organisation.id}",
                    "total_amount_cents": 5000,
                    "currency": "NGN",
                },
            }
        )

    assert result["handled"] is True
    assert result["action"] == "paystack_checkout"
    intent = await BillingPaymentIntent.objects.aget(reference="inv-inv-42")
    assert intent.authorization_url
    assert result["checkout_url"] == intent.authorization_url
    assert intent.amount_cents == 5000
    assert "kora_seat_charges" not in (intent.provider_payload or {})
    gateway.initialize_checkout.assert_awaited_once()
    assert gateway.initialize_checkout.await_args.kwargs["email"] == (
        "no-reply@example.com"
    )
    assert await OutboxEvent.objects.filter(
        event_type="billing.invoice_ready", aggregate_id=intent.id
    ).aexists()


@pytest.mark.django_db
@override_settings(
    DEBUG=True,
    PAYSTACK_SECRET_KEY="sk_test_secret",
    LAGO_API_URL="",
    LAGO_API_KEY="",
    DEFAULT_FROM_EMAIL="no-reply@example.com",
)
async def test_subscription_invoice_checkout_adds_kora_seat_charges(organisation):
    from apps.identity.models import OrganisationMembership
    from testkit import factories

    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        lago_wallet_id="w1",
        currency="NGN",
        plan_code="kora_default",
        pending_plan_code="kora_starter_monthly",
        pending_subscription_external_id=f"org:{organisation.id}:pending",
        pending_change_status="awaiting_payment",
    )

    for _ in range(2):
        await factories.MembershipFactory.create(
            organisation=organisation,
            status=OrganisationMembership.Status.ACTIVE,
        )

    gateway = MagicMock()
    gateway.name = "paystack"
    gateway.initialize_checkout = AsyncMock(
        return_value=CheckoutSession(
            reference="inv-inv-seats",
            authorization_url="https://checkout.paystack.com/seats",
        )
    )

    workspace_cents = 4_500_000
    seat_cents = 3_800_000 * 2

    with patch(
        "apps.billing.services.paystack.checkout.get_gateway", return_value=gateway
    ):
        result = await handle_lago_webhook(
            {
                "webhook_type": "invoice.created",
                "invoice": {
                    "lago_id": "inv-seats",
                    "external_customer_id": f"org:{organisation.id}",
                    "total_amount_cents": workspace_cents,
                    "currency": "NGN",
                    "subscriptions": [
                        {
                            "external_id": f"org:{organisation.id}:pending",
                        }
                    ],
                },
            }
        )

    assert result["handled"] is True
    intent = await BillingPaymentIntent.objects.aget(reference="inv-inv-seats")
    assert intent.amount_cents == workspace_cents + seat_cents

    assert intent.provider_payload["kora_seat_charges"] == {
        "plan_code": "kora_starter_monthly",
        "units": 2,
        "unit_amount_cents": 3_800_000,
        "period_months": 1,
        "amount_cents": seat_cents,
    }

    assert gateway.initialize_checkout.await_args.kwargs["amount_cents"] == (
        workspace_cents + seat_cents
    )


@pytest.mark.django_db
@override_settings(
    DEBUG=True,
    PAYSTACK_SECRET_KEY="sk_test_secret",
    LAGO_API_URL="",
    LAGO_API_KEY="",
)
async def test_wallet_top_up_invoice_does_not_add_seat_charges(organisation):
    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        lago_wallet_id="wallet-credit",
        currency="NGN",
        plan_code="kora_starter_monthly",
    )

    gateway = MagicMock()
    gateway.name = "paystack"
    gateway.initialize_checkout = AsyncMock(
        return_value=CheckoutSession(
            reference="inv-credit-invoice-seats",
            authorization_url="https://checkout.paystack.com/credit",
        )
    )
    with patch(
        "apps.billing.services.paystack.checkout.get_gateway", return_value=gateway
    ):
        result = await handle_lago_webhook(
            {
                "webhook_type": "invoice.paid_credit_added",
                "object_type": "invoice",
                "invoice": {
                    "lago_id": "credit-invoice-seats",
                    "invoice_type": "credit",
                    "payment_status": "pending",
                    "currency": "NGN",
                    "total_amount_cents": 10_000,
                    "customer": {"external_id": f"org:{organisation.id}"},
                    "fees": [
                        {
                            "units": "100.0",
                            "item": {"item_type": "WalletTransaction"},
                        }
                    ],
                },
            }
        )

    assert result["handled"] is True
    intent = await BillingPaymentIntent.objects.aget(
        reference="inv-credit-invoice-seats"
    )
    assert intent.amount_cents == 10_000
    assert intent.purpose == BillingPaymentIntent.Purpose.WALLET_TOP_UP
    assert "kora_seat_charges" not in (intent.provider_payload or {})


@pytest.mark.django_db
@override_settings(DEBUG=True, PAYSTACK_SECRET_KEY="sk_test_secret")
async def test_duplicate_paystack_reference_reuses_concurrent_intent(organisation):
    gateway = MagicMock()
    gateway.name = BillingPaymentIntent.Gateway.PAYSTACK

    async def initialize_checkout(**kwargs):
        await BillingPaymentIntent.objects.acreate(
            organisation=organisation,
            gateway=BillingPaymentIntent.Gateway.PAYSTACK,
            purpose=BillingPaymentIntent.Purpose.WALLET_TOP_UP,
            lago_invoice_id="inv-race",
            reference=kwargs["reference"],
            amount_cents=10_000,
            currency="NGN",
            status=BillingPaymentIntent.Status.PENDING,
            authorization_url="https://checkout.paystack.com/shared",
        )
        raise PaystackError(
            "Paystack initialize failed (400): Duplicate Transaction Reference",
            body={"message": "Duplicate Transaction Reference"},
        )

    gateway.initialize_checkout = AsyncMock(side_effect=initialize_checkout)
    with patch(
        "apps.billing.services.paystack.checkout.get_gateway", return_value=gateway
    ):
        intent = await start_invoice_checkout(
            lago_invoice_id="inv-race",
            amount_cents=10_000,
            currency="NGN",
            email="billing@example.com",
            organisation=organisation,
            purpose=BillingPaymentIntent.Purpose.WALLET_TOP_UP,
        )

    assert intent.authorization_url == "https://checkout.paystack.com/shared"
    assert gateway.initialize_checkout.await_count == 1


@pytest.mark.django_db
@override_settings(DEBUG=True, PAYSTACK_SECRET_KEY="", LAGO_API_URL="", LAGO_API_KEY="")
async def test_credit_invoice_webhook_identifies_wallet_top_up(organisation):
    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        lago_wallet_id="wallet-credit",
        currency="NGN",
    )

    gateway = MagicMock()
    gateway.name = "paystack"
    gateway.initialize_checkout = AsyncMock(
        return_value=CheckoutSession(
            reference="inv-credit-invoice-1",
            authorization_url="https://checkout.paystack.com/credit-1",
        )
    )
    with patch(
        "apps.billing.services.paystack.checkout.get_gateway", return_value=gateway
    ):
        result = await handle_lago_webhook(
            {
                "webhook_type": "invoice.paid_credit_added",
                "object_type": "invoice",
                "invoice": {
                    "lago_id": "credit-invoice-1",
                    "invoice_type": "credit",
                    "payment_status": "pending",
                    "currency": "NGN",
                    "total_amount_cents": 10_000,
                    "customer": {"external_id": f"org:{organisation.id}"},
                    "fees": [
                        {
                            "units": "100.0",
                            "item": {"item_type": "WalletTransaction"},
                        }
                    ],
                },
            }
        )

    assert result["handled"] is True
    intent = await BillingPaymentIntent.objects.aget(reference="inv-credit-invoice-1")
    assert intent.purpose == BillingPaymentIntent.Purpose.WALLET_TOP_UP
    assert intent.provider_payload["kora_wallet_top_up"] == {
        "credits": 100,
        "lago_wallet_transaction_id": "",
    }


@pytest.mark.django_db
@override_settings(
    DEBUG=True,
    PAYSTACK_SECRET_KEY="sk_test_secret",
    LAGO_API_URL="http://lago.test",
    LAGO_API_KEY="key",
)
async def test_charge_success_marks_lago_paid_once(organisation):
    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        lago_wallet_id="wallet-99",
        currency="NGN",
    )

    intent = await _intent(
        organisation,
        "lago-inv-inv-99",
        provider_payload={
            "kora_wallet_top_up": {
                "credits": 100,
                "lago_wallet_transaction_id": "tx-99",
            }
        },
    )

    lago = fake_lago_client()
    with (
        patch(
            "apps.billing.services.paystack.webhooks.get_gateway",
            return_value=fake_gateway(_verified(intent.reference)),
        ),
        patch("apps.billing.services.paystack.webhooks.LagoClient", return_value=lago),
    ):
        r1 = await handle_paystack_webhook(_charge(intent.reference))
        r2 = await handle_paystack_webhook(_charge(intent.reference))

    assert r1["action"] == "mark_lago_paid"
    assert r2["action"] == "already_succeeded"
    assert lago.update_invoice_payment_status.await_count == 1
    await intent.arefresh_from_db()
    assert intent.status == BillingPaymentIntent.Status.SUCCEEDED
    assert intent.provider_payload["verify"] == {"status": True}

    assert (
        await OutboxEvent.objects.filter(
            event_type="billing.payment_succeeded"
        ).acount()
        == 1
    )

    wallet = await OrgCreditWallet.objects.aget(organisation=organisation)
    assert wallet.balance == 100

    lago_result = await handle_lago_webhook(
        {
            "webhook_type": "wallet_transaction.settled",
            "wallet_transaction": {
                "lago_id": "tx-99",
                "external_customer_id": f"org:{organisation.id}",
                "credit_amount": "100",
                "status": "settled",
            },
        }
    )

    assert lago_result["handled"] is True
    await wallet.arefresh_from_db()
    assert wallet.balance == 100

    assert (
        await CreditLedgerEntry.objects.filter(
            organisation=organisation, idempotency_key="lago:tx-99"
        ).acount()
        == 1
    )


@pytest.mark.django_db
@override_settings(DEBUG=True, LAGO_API_URL="", LAGO_API_KEY="")
async def test_failed_verification_marks_intent_failed(organisation):
    intent = await _intent(organisation, "lago-inv-inv-bad")
    with patch(
        "apps.billing.services.paystack.webhooks.get_gateway",
        return_value=fake_gateway(_verified(intent.reference, status="failed")),
    ):
        result = await handle_paystack_webhook(_charge(intent.reference))

    assert result["action"] == "verify_failed"
    await intent.arefresh_from_db()
    assert intent.status == BillingPaymentIntent.Status.FAILED
    assert not await OrgCreditWallet.objects.filter(organisation=organisation).aexists()
    assert await OutboxEvent.objects.filter(
        event_type="billing.payment_failed"
    ).aexists()


@pytest.mark.django_db
@override_settings(DEBUG=True, LAGO_API_URL="", LAGO_API_KEY="")
@pytest.mark.parametrize(
    "verified_kwargs",
    [
        {"reference": "different-reference"},
        {"amount_cents": 2501},
        {"currency": "USD"},
    ],
    ids=["reference", "amount", "currency"],
)
async def test_successful_provider_verification_rejects_mismatches(
    organisation, verified_kwargs
):
    intent = await _intent(organisation, "lago-inv-inv-mismatch")
    with patch(
        "apps.billing.services.paystack.webhooks.get_gateway",
        return_value=fake_gateway(
            _verified(
                verified_kwargs.get("reference", intent.reference),
                amount_cents=verified_kwargs.get("amount_cents", intent.amount_cents),
                currency=verified_kwargs.get("currency", intent.currency),
            )
        ),
    ):
        result = await handle_paystack_webhook(_charge(intent.reference))

    assert result["action"] == "verification_mismatch"
    await intent.arefresh_from_db()
    assert intent.status == BillingPaymentIntent.Status.FAILED
    assert not await OrgCreditWallet.objects.filter(organisation=organisation).aexists()


@pytest.mark.django_db
@override_settings(DEBUG=True, LAGO_API_URL="", LAGO_API_KEY="")
async def test_charge_failed_does_not_undo_a_success(organisation):
    intent = await _intent(
        organisation, "lago-inv-inv-done", status=BillingPaymentIntent.Status.SUCCEEDED
    )
    result = await handle_paystack_webhook(_charge(intent.reference, "charge.failed"))
    assert result["action"] == "already_succeeded"
    await intent.arefresh_from_db()
    assert intent.status == BillingPaymentIntent.Status.SUCCEEDED
    assert not await OutboxEvent.objects.filter(
        event_type="billing.payment_failed"
    ).aexists()


@pytest.mark.django_db
@override_settings(DEBUG=True, LAGO_API_URL="", LAGO_API_KEY="")
async def test_settle_rolls_back_when_the_receipt_event_fails(organisation):
    intent = await _intent(organisation, "lago-inv-inv-rb")
    with (
        patch(
            "apps.billing.services.paystack.webhooks.get_gateway",
            return_value=fake_gateway(_verified(intent.reference)),
        ),
        patch(
            "apps.billing.services.events.write_outbox_event",
            side_effect=RuntimeError("outbox down"),
        ),
        pytest.raises(RuntimeError),
    ):
        await handle_paystack_webhook(_charge(intent.reference))

    await intent.arefresh_from_db()
    assert intent.status == BillingPaymentIntent.Status.PENDING


@pytest.mark.django_db
@override_settings(DEBUG=True, PAYSTACK_SECRET_KEY="sk_test_secret")
async def test_paystack_webhook_http_rejects_bad_signature():
    body = json.dumps(_charge("x")).encode()
    response = await AuthenticatedTestAsyncClient().post(
        PAYSTACK_WEBHOOK,
        data=body,
        headers={"x-paystack-signature": "deadbeef"},
    )

    assert response.status_code == 403


@pytest.mark.django_db
@override_settings(DEBUG=True, PAYSTACK_SECRET_KEY="sk_test_secret")
async def test_paystack_webhook_http_queues_and_resolves_provider_log(organisation):
    await _intent(organisation, "lago-inv-inv-http", amount_cents=2500)
    body = json.dumps(_charge("lago-inv-inv-http")).encode()
    sig = hmac.new(b"sk_test_secret", msg=body, digestmod=hashlib.sha512).hexdigest()

    with (
        patch(
            "apps.billing.services.paystack.webhooks.get_gateway",
            return_value=fake_gateway(_verified("lago-inv-inv-http")),
        ),
        patch(
            "apps.billing.services.paystack.webhooks.lago_configured",
            return_value=False,
        ),
    ):
        # Signature checked via real PaystackGateway on the view.
        # CELERY_TASK_ALWAYS_EAGER runs the worker inline after enqueue.
        response = await AuthenticatedTestAsyncClient().post(
            PAYSTACK_WEBHOOK,
            data=body,
            headers={"x-paystack-signature": sig},
        )

    assert response.status_code == 200
    body_json = response.json()
    assert body_json["ok"] is True
    assert body_json["queued"] is True
    log = await ProviderLog.objects.aget(id=body_json["provider_log_id"])
    assert log.provider == ProviderLog.Providers.PAYSTACK
    assert log.kind == "charge.success"
    assert log.resolved is True
    intent = await BillingPaymentIntent.objects.aget(reference="lago-inv-inv-http")
    assert intent.status == BillingPaymentIntent.Status.SUCCEEDED


@pytest.mark.django_db
@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
async def test_pending_invoice_resolution_prefers_the_newest(organisation):
    lago = fake_lago_client(
        list_invoices={
            "invoices": [
                {"lago_id": "old", "created_at": "2026-01-01T00:00:00Z"},
                {"lago_id": "new", "created_at": "2026-01-02T00:00:00Z"},
            ]
        }
    )

    async def get_invoice(*, lago_invoice_id):
        fees = [{"item": {"item_type": "WalletTransaction"}}]
        return {"invoice": {"lago_id": lago_invoice_id, "fees": fees}}

    lago.get_invoice.side_effect = get_invoice
    with patch("apps.billing.services.paystack.checkout.LagoClient", return_value=lago):
        invoice = await resolve_pending_invoice_for_customer(
            external_customer_id=f"org:{organisation.id}",
            attempts=1,
        )

    assert invoice is not None
    assert invoice["lago_id"] == "new"


@pytest.mark.django_db
@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
async def test_pending_invoice_follows_the_wallet_transaction_when_the_response_lags(
    organisation,
):
    lago = fake_lago_client(
        get_wallet_transaction={
            "wallet_transaction": {"lago_id": "tx-9", "lago_invoice_id": "inv-late"}
        },
        get_invoice={"invoice": {"lago_id": "inv-late", "total_amount_cents": 500}},
    )
    with patch("apps.billing.services.paystack.checkout.LagoClient", return_value=lago):
        invoice = await resolve_pending_invoice_for_customer(
            external_customer_id=f"org:{organisation.id}",
            wallet_tx_response={
                "wallet_transactions": [{"lago_id": "tx-9", "lago_invoice_id": None}]
            },
            wallet_transaction_id="tx-9",
        )

    assert invoice is not None
    assert invoice["lago_id"] == "inv-late"
    lago.get_wallet_transaction.assert_awaited_once_with(lago_id="tx-9")
    lago.list_invoices.assert_not_awaited()


@pytest.mark.django_db
@override_settings(
    DEBUG=True,
    LAGO_API_URL="http://lago.test",
    LAGO_API_KEY="key",
    PAYSTACK_SECRET_KEY="sk_test_secret",
)
async def test_top_up_returns_checkout_url(organisation):
    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        lago_wallet_id="wallet-1",
        currency="NGN",
    )

    lago = fake_lago_client(
        create_wallet_transaction={
            "wallet_transactions": [{"lago_id": "tx-1", "lago_invoice_id": "inv-top"}]
        },
        get_invoice={
            "invoice": {
                "lago_id": "inv-top",
                "total_amount_cents": 10000,
                "currency": "NGN",
                "external_customer_id": f"org:{organisation.id}",
            }
        },
    )

    gateway = MagicMock()
    gateway.name = "paystack"
    gateway.initialize_checkout = AsyncMock(
        return_value=CheckoutSession(
            reference="inv-inv-top",
            authorization_url="https://checkout.paystack.com/top",
        )
    )
    with (
        patch("apps.billing.services.wallet.topup.LagoClient", return_value=lago),
        patch("apps.billing.services.paystack.checkout.LagoClient", return_value=lago),
        patch(
            "apps.billing.services.paystack.checkout.get_gateway", return_value=gateway
        ),
    ):
        snap = await request_top_up(
            organisation=organisation,
            amount=100,
            idempotency_key="top-1",
            email="billing@example.com",
        )

    assert snap["pending_lago_top_up"] is True
    assert snap["checkout_url"]
    assert snap["payment_reference"] == "inv-inv-top"
    assert snap["top_up_amount_cents"] == 10_000
    assert snap["top_up_currency"] == "NGN"
    intent = await BillingPaymentIntent.objects.aget(reference="inv-inv-top")
    assert intent.provider_payload["kora_wallet_top_up"] == {
        "credits": 100,
        "lago_wallet_transaction_id": "tx-1",
    }
    assert intent.purpose == BillingPaymentIntent.Purpose.WALLET_TOP_UP


@pytest.mark.django_db
@override_settings(
    DEBUG=True,
    PAYSTACK_SECRET_KEY="sk_test_secret",
    LAGO_API_URL="http://lago.test",
    LAGO_API_KEY="key",
)
async def test_top_up_retry_reuses_invoice_after_paystack_email_rejection(organisation):
    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        lago_wallet_id="wallet-retry",
        currency="NGN",
    )

    lago = fake_lago_client(
        create_wallet_transaction={
            "wallet_transactions": [
                {"lago_id": "tx-retry", "lago_invoice_id": "inv-retry"}
            ]
        },
        get_invoice={
            "invoice": {
                "lago_id": "inv-retry",
                "total_amount_cents": 10_000,
                "currency": "NGN",
                "external_customer_id": f"org:{organisation.id}",
            }
        },
    )

    gateway = MagicMock()
    gateway.name = "paystack"
    gateway.initialize_checkout = AsyncMock(
        side_effect=[
            PaystackError(
                "Paystack initialize failed (400)",
                status_code=400,
                body={"message": "Invalid email"},
            ),
            CheckoutSession(
                reference="lago-inv-inv-retry",
                authorization_url="https://checkout.paystack.com/retry",
            ),
        ]
    )

    with (
        patch("apps.billing.services.wallet.topup.LagoClient", return_value=lago),
        patch("apps.billing.services.paystack.checkout.LagoClient", return_value=lago),
        patch(
            "apps.billing.services.paystack.checkout.get_gateway", return_value=gateway
        ),
        pytest.raises(ValidationError, match="billing email"),
    ):
        await request_top_up(
            organisation=organisation,
            amount=100,
            idempotency_key="retry-key",
            email="invalid@example.invalid",
        )

    intent = await BillingPaymentIntent.objects.aget(
        organisation=organisation, idempotency_key="retry-key"
    )
    assert intent.status == BillingPaymentIntent.Status.FAILED
    assert intent.provider_payload["kora_wallet_top_up"] == {
        "credits": 100,
        "lago_wallet_transaction_id": "tx-retry",
    }

    with (
        patch("apps.billing.services.wallet.topup.LagoClient", return_value=lago),
        patch("apps.billing.services.paystack.checkout.LagoClient", return_value=lago),
        patch(
            "apps.billing.services.paystack.checkout.get_gateway", return_value=gateway
        ),
    ):
        result = await request_top_up(
            organisation=organisation,
            amount=100,
            idempotency_key="retry-key",
            email="billing@example.com",
        )

    assert result["checkout_url"] == "https://checkout.paystack.com/retry"
    assert result["top_up_amount_cents"] == 10_000
    assert lago.create_wallet_transaction.await_count == 1
    assert gateway.initialize_checkout.await_count == 2


@pytest.mark.django_db
@override_settings(
    DEBUG=True,
    PAYSTACK_SECRET_KEY="sk_test_secret",
    LAGO_API_URL="http://lago.test",
    LAGO_API_KEY="key",
)
async def test_top_up_associates_transaction_after_early_payment(organisation):
    link = await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        lago_wallet_id="wallet-race",
        currency="NGN",
    )

    lago = fake_lago_client(
        create_wallet_transaction={
            "wallet_transactions": [
                {"lago_id": "tx-race", "lago_invoice_id": "inv-race"}
            ]
        },
        get_invoice={
            "invoice": {
                "lago_id": "inv-race",
                "total_amount_cents": 10_000,
                "currency": "NGN",
                "external_customer_id": link.external_customer_id,
            }
        },
    )

    gateway = MagicMock()
    gateway.name = "paystack"
    gateway.initialize_checkout = AsyncMock(
        return_value=CheckoutSession(
            reference="inv-inv-race",
            authorization_url="https://checkout.paystack.com/race",
        )
    )
    with (
        patch(
            "apps.billing.services.paystack.checkout.get_gateway", return_value=gateway
        ),
    ):
        await handle_lago_webhook(
            {
                "webhook_type": "invoice.paid_credit_added",
                "invoice": {
                    "lago_id": "inv-race",
                    "invoice_type": "credit",
                    "payment_status": "pending",
                    "currency": "NGN",
                    "total_amount_cents": 10_000,
                    "customer": {"external_id": link.external_customer_id},
                    "fees": [
                        {
                            "units": "100.0",
                            "item": {"item_type": "WalletTransaction"},
                        }
                    ],
                },
            }
        )

    intent = await BillingPaymentIntent.objects.aget(reference="inv-inv-race")
    intent.status = BillingPaymentIntent.Status.SUCCEEDED
    await intent.asave(update_fields=["status", "updated_at"])
    await intent.arefresh_from_db()
    assert intent.status == BillingPaymentIntent.Status.SUCCEEDED

    with (
        patch("apps.billing.services.wallet.topup.LagoClient", return_value=lago),
        patch("apps.billing.services.paystack.checkout.LagoClient", return_value=lago),
    ):
        await request_top_up(
            organisation=organisation,
            amount=100,
            idempotency_key="race-topup",
            email="billing@example.com",
        )

    await intent.arefresh_from_db()
    assert intent.purpose == BillingPaymentIntent.Purpose.WALLET_TOP_UP
    assert (
        intent.provider_payload["kora_wallet_top_up"]["lago_wallet_transaction_id"]
        == "tx-race"
    )
    wallet = await OrgCreditWallet.objects.aget(organisation=organisation)
    assert wallet.balance == 100
    assert gateway.initialize_checkout.await_count == 1


def test_paystack_gateway_signature_roundtrip():
    gw = PaystackGateway()
    body = b'{"event":"charge.success"}'

    with override_settings(PAYSTACK_SECRET_KEY="secret"):
        good = hmac.new(b"secret", msg=body, digestmod=hashlib.sha512).hexdigest()
        assert gw.verify_webhook_signature(body=body, signature_header=good) is True
        assert gw.verify_webhook_signature(body=body, signature_header="nope") is False


@override_settings(PAYSTACK_SECRET_KEY="sk_test_secret")
async def test_paystack_initialize_error_includes_provider_message():
    with respx.mock(
        assert_all_called=True,
        base_url="https://api.paystack.co",
    ) as router:
        router.post("/transaction/initialize").mock(
            return_value=Response(
                400,
                json={"status": False, "message": "Invalid email"},
            )
        )
        with pytest.raises(PaystackError, match="Invalid email"):
            await PaystackGateway().initialize_checkout(
                email="billing@example.com",
                amount_cents=10_000,
                reference="lago-inv-inv-42",
                currency="NGN",
            )


async def test_invoice_started_under_the_old_reference_is_not_paid_twice(organisation):
    # Payments made before references stopped naming the billing provider.
    legacy = await _intent(
        organisation,
        "lago-inv-inv-legacy",
        purpose=BillingPaymentIntent.Purpose.INVOICE,
    )

    gateway = MagicMock()
    gateway.initialize_checkout = AsyncMock()
    with patch(
        "apps.billing.services.paystack.checkout.get_gateway", return_value=gateway
    ):
        intent = await start_invoice_checkout(
            lago_invoice_id="inv-legacy",
            amount_cents=2500,
            currency="NGN",
            email="owner@example.com",
            organisation=organisation,
        )

    assert intent.pk == legacy.pk
    gateway.initialize_checkout.assert_not_awaited()
    assert (
        await BillingPaymentIntent.objects.filter(lago_invoice_id="inv-legacy").acount()
        == 1
    )


def _listed(*ids: str) -> dict:
    """Lago's invoice list, newest first. It names no subscription."""

    return {
        "invoices": [
            {
                "lago_id": lago_id,
                "invoice_type": "subscription",
                "created_at": f"2026-01-{len(ids) - index:02d}T00:00:00Z",
            }
            for index, lago_id in enumerate(ids)
        ]
    }


def _lago_with_details(listed: dict, subscriptions: dict[str, str]):
    """``subscriptions`` maps an invoice id to the subscription its detail names."""

    async def get_invoice(*, lago_invoice_id):
        external_id = subscriptions.get(lago_invoice_id)
        named = [{"external_id": external_id}] if external_id else []
        return {"invoice": {"lago_id": lago_invoice_id, "subscriptions": named}}

    lago = fake_lago_client(list_invoices=listed)
    lago.get_invoice.side_effect = get_invoice

    return lago


async def _resolve(lago) -> dict | None:
    return await resolve_subscription_invoice(
        external_customer_id="org:1",
        subscription_external_id="sub-mine",
        client=lago,
        attempts=2,
        delay_seconds=0,
    )


@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
async def test_subscription_invoice_is_identified_from_its_detail():
    lago = _lago_with_details(
        _listed("other", "mine"), {"other": "sub-other", "mine": "sub-mine"}
    )
    invoice = await _resolve(lago)
    assert invoice is not None
    assert invoice["lago_id"] == "mine"


@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
async def test_another_subscriptions_invoice_is_never_taken():
    lago = _lago_with_details(_listed("other"), {"other": "sub-other"})
    assert await _resolve(lago) is None


@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
async def test_invoice_naming_no_subscription_is_taken_on_the_last_poll():
    lago = _lago_with_details(_listed("other", "unnamed"), {"other": "sub-other"})
    invoice = await _resolve(lago)
    assert invoice is not None
    assert invoice["lago_id"] == "unnamed"
    assert lago.list_invoices.await_count == 2


@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
async def test_invoice_that_cannot_be_read_is_not_charged():
    lago = fake_lago_client(list_invoices=_listed("unreadable"))
    lago.get_invoice.side_effect = RuntimeError("unavailable")
    assert await _resolve(lago) is None


def _wallet_lago(invoices: list[dict], details: dict[str, str]):
    """Pending invoices whose transaction never names its invoice.

    ``details`` maps a top-up invoice id to the wallet transaction it bills; the
    other invoices bill a subscription. Like Lago's list, ``invoices`` has no fees.
    """

    async def get_invoice(*, lago_invoice_id):
        transaction_id = details.get(lago_invoice_id)
        item = (
            {"item_type": "WalletTransaction", "lago_item_id": transaction_id}
            if transaction_id
            else {"item_type": "Subscription"}
        )
        return {"invoice": {"lago_id": lago_invoice_id, "fees": [{"item": item}]}}

    lago = fake_lago_client(
        list_invoices={"invoices": invoices},
        get_wallet_transaction={"wallet_transaction": {"lago_id": "tx-mine"}},
    )
    lago.get_invoice.side_effect = get_invoice

    return lago


def _pending(lago_id: str, kind: str, day: int) -> dict:
    return {
        "lago_id": lago_id,
        "invoice_type": kind,
        "created_at": f"2026-01-{day:02d}T00:00:00Z",
    }


async def _resolve_top_up(lago) -> dict | None:
    with patch("apps.billing.services.paystack.checkout.LagoClient", return_value=lago):
        return await resolve_pending_invoice_for_customer(
            external_customer_id="org:1",
            wallet_transaction_id="tx-mine",
            attempts=2,
            delay_seconds=0,
        )


@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
async def test_top_up_never_takes_a_subscription_invoice():
    lago = _wallet_lago([_pending("plan", "subscription", 2)], {})
    assert await _resolve_top_up(lago) is None


@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
async def test_top_up_takes_its_own_invoice_over_newer_ones():
    lago = _wallet_lago(
        [
            _pending("plan", "subscription", 3),
            _pending("another-top-up", "credit", 2),
            _pending("mine", "credit", 1),
        ],
        {"another-top-up": "tx-other", "mine": "tx-mine"},
    )

    invoice = await _resolve_top_up(lago)
    assert invoice is not None
    assert invoice["lago_id"] == "mine"


@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
async def test_top_up_invoice_that_cannot_be_read_is_not_charged():
    lago = _wallet_lago([_pending("mine", "credit", 1)], {})
    lago.get_invoice.side_effect = RuntimeError("unavailable")
    assert await _resolve_top_up(lago) is None
