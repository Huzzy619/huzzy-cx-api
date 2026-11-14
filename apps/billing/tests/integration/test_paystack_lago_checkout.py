"""Paystack ↔ Lago checkout: gateway, webhook, idempotent paid path."""

from __future__ import annotations

import hashlib
import hmac
import json
from unittest.mock import patch

import pytest
from django.test import override_settings

from apps.billing.models import BillingCustomerLink, BillingPaymentIntent
from apps.billing.payment_gateways.base import VerifiedTransaction
from apps.billing.payment_gateways.paystack.client import PaystackGateway
from apps.billing.services.checkout import start_invoice_checkout
from apps.billing.services.paystack_webhooks import handle_paystack_webhook
from apps.billing.services.topup import request_top_up
from apps.billing.services.webhooks import handle_lago_webhook
from apps.common.models import ProviderLog
from apps.common.outbox import OutboxEvent
from testkit.billing import fake_gateway, fake_lago_client
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = pytest.mark.integration

PAYSTACK_WEBHOOK = "/api/v1/webhooks/paystack/"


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


def _verified(reference: str, status: str = "success") -> VerifiedTransaction:
    return VerifiedTransaction(
        reference=reference,
        status=status,
        amount_cents=2500,
        currency="NGN",
        raw={"status": True},
    )


def _charge(reference: str, event: str = "charge.success") -> dict:
    return {"event": event, "data": {"reference": reference, "status": "success"}}


@pytest.mark.django_db
@override_settings(DEBUG=True, PAYSTACK_SECRET_KEY="")
async def test_start_invoice_checkout_stub_when_paystack_unconfigured(organisation):
    intent = await start_invoice_checkout(
        lago_invoice_id="inv-1",
        amount_cents=10_000,
        currency="NGN",
        email="ops@example.com",
        organisation=organisation,
        purpose=BillingPaymentIntent.Purpose.WALLET_TOP_UP,
        idempotency_key="k1",
    )
    assert intent.reference == "lago-inv-inv-1"
    assert intent.status == BillingPaymentIntent.Status.PENDING
    assert intent.authorization_url
    assert (intent.provider_payload or {}).get("stub") is True

    again = await start_invoice_checkout(
        lago_invoice_id="inv-1",
        amount_cents=10_000,
        currency="NGN",
        email="ops@example.com",
        organisation=organisation,
    )
    assert again.id == intent.id


@pytest.mark.django_db
@override_settings(DEBUG=True, PAYSTACK_SECRET_KEY="", LAGO_API_URL="", LAGO_API_KEY="")
async def test_invoice_created_webhook_starts_checkout(organisation):
    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        lago_wallet_id="w1",
        currency="NGN",
    )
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
    intent = await BillingPaymentIntent.objects.aget(reference="lago-inv-inv-42")
    assert intent.authorization_url
    assert result["checkout_url"] == intent.authorization_url
    assert await OutboxEvent.objects.filter(
        event_type="billing.invoice_ready", aggregate_id=intent.id
    ).aexists()


@pytest.mark.django_db
@override_settings(
    DEBUG=True,
    PAYSTACK_SECRET_KEY="sk_test_secret",
    LAGO_API_URL="http://lago.test",
    LAGO_API_KEY="key",
)
async def test_charge_success_marks_lago_paid_once(organisation):
    intent = await _intent(organisation, "lago-inv-inv-99")
    lago = fake_lago_client()
    with (
        patch(
            "apps.billing.services.paystack_webhooks.get_gateway",
            return_value=fake_gateway(_verified(intent.reference)),
        ),
        patch("apps.billing.services.paystack_webhooks.LagoClient", return_value=lago),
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


@pytest.mark.django_db
@override_settings(DEBUG=True, LAGO_API_URL="", LAGO_API_KEY="")
async def test_failed_verification_marks_intent_failed(organisation):
    intent = await _intent(organisation, "lago-inv-inv-bad")
    with patch(
        "apps.billing.services.paystack_webhooks.get_gateway",
        return_value=fake_gateway(_verified(intent.reference, status="failed")),
    ):
        result = await handle_paystack_webhook(_charge(intent.reference))
    assert result["action"] == "verify_failed"
    await intent.arefresh_from_db()
    assert intent.status == BillingPaymentIntent.Status.FAILED
    assert await OutboxEvent.objects.filter(
        event_type="billing.payment_failed"
    ).aexists()


@pytest.mark.django_db
@override_settings(DEBUG=True, LAGO_API_URL="", LAGO_API_KEY="")
async def test_charge_failed_does_not_undo_a_success(organisation):
    intent = await _intent(
        organisation, "lago-inv-inv-done", status=BillingPaymentIntent.Status.SUCCEEDED
    )
    result = await handle_paystack_webhook(_charge(intent.reference, "charge.failed"))
    assert result["action"] == "mark_failed"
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
            "apps.billing.services.paystack_webhooks.get_gateway",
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
    await _intent(organisation, "lago-inv-inv-http", amount_cents=100)
    body = json.dumps(_charge("lago-inv-inv-http")).encode()
    sig = hmac.new(b"sk_test_secret", msg=body, digestmod=hashlib.sha512).hexdigest()

    with (
        patch(
            "apps.billing.services.paystack_webhooks.get_gateway",
            return_value=fake_gateway(_verified("lago-inv-inv-http")),
        ),
        patch(
            "apps.billing.services.paystack_webhooks.lago_configured",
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
@override_settings(
    DEBUG=True,
    LAGO_API_URL="http://lago.test",
    LAGO_API_KEY="key",
    PAYSTACK_SECRET_KEY="",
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
    with (
        patch("apps.billing.services.topup.LagoClient", return_value=lago),
        patch("apps.billing.services.checkout.LagoClient", return_value=lago),
    ):
        snap = await request_top_up(
            organisation=organisation,
            amount=100,
            idempotency_key="top-1",
        )
    assert snap["pending_lago_top_up"] is True
    assert snap["checkout_url"]
    assert snap["payment_reference"] == "lago-inv-inv-top"
    assert await BillingPaymentIntent.objects.filter(
        reference="lago-inv-inv-top"
    ).aexists()


def test_paystack_gateway_signature_roundtrip():
    gw = PaystackGateway()
    body = b'{"event":"charge.success"}'
    with override_settings(PAYSTACK_SECRET_KEY="secret"):
        good = hmac.new(b"secret", msg=body, digestmod=hashlib.sha512).hexdigest()
        assert gw.verify_webhook_signature(body=body, signature_header=good) is True
        assert gw.verify_webhook_signature(body=body, signature_header="nope") is False
