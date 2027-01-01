"""S13 Lago dual-ledger: usage outbox, wallet bridge, top-up gates."""

import base64
import hashlib
import hmac
from unittest.mock import patch

import pytest
from asgiref.sync import async_to_sync
from django.test import override_settings

from apps.billing.lago_client import LagoAPIError
from apps.billing.models import (
    BillingCustomerLink,
    CreditLedgerEntry,
    OrgCreditWallet,
    UsageEmissionAudit,
)
from apps.billing.services.lago.provision import provision_organisation_billing
from apps.billing.services.lago.usage import push_usage_metric, record_usage
from apps.billing.services.lago.webhooks import (
    handle_lago_webhook,
    verify_lago_signature,
)
from apps.billing.services.wallet.credits import hold_credits, top_up_credits
from apps.billing.services.wallet.topup import request_top_up
from apps.common.exceptions import ValidationError
from apps.common.outbox import OutboxEvent
from testkit.billing import fake_lago_client
from workers import outbox_tasks

pytestmark = [pytest.mark.integration, pytest.mark.django_db]

USAGE_KEY = "llm_token_20260101_x_1"
USAGE_PAYLOAD = {
    "idempotency_key": USAGE_KEY,
    "metric_code": "llm_token",
    "properties": {"tokens": 10},
}


async def _link(organisation, **fields) -> BillingCustomerLink:
    return await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        **fields,
    )


async def test_record_usage_writes_outbox_once(organisation):
    usage = dict(
        organisation=organisation,
        metric_code="telephony_minute",
        properties={"minutes": 3},
        idempotency_key="telephony_minute_20260101_x_call1",
        ref="call1",
    )

    a1 = await record_usage(**usage)
    a2 = await record_usage(**usage)
    assert a1.id == a2.id

    assert (
        await OutboxEvent.objects.filter(
            organisation=organisation, event_type="billing.usage_recorded"
        ).acount()
        == 1
    )


async def test_record_usage_rolls_back_audit_when_outbox_fails(organisation):
    with (
        patch(
            "apps.billing.services.lago.usage.write_outbox_event",
            side_effect=RuntimeError("outbox down"),
        ),
        pytest.raises(RuntimeError),
    ):
        await record_usage(
            organisation=organisation,
            metric_code="llm_token",
            idempotency_key="rolled-back",
        )

    assert not await UsageEmissionAudit.objects.filter(
        idempotency_key="rolled-back"
    ).aexists()


@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
async def test_push_usage_metric_idempotent(organisation):
    await _link(organisation, lago_wallet_id="w1")

    await record_usage(
        organisation=organisation,
        metric_code="llm_token",
        properties={"tokens": 10},
        idempotency_key=USAGE_KEY,
    )

    client = fake_lago_client()
    with patch("apps.billing.services.lago.usage.LagoClient", return_value=client):
        await push_usage_metric(
            organisation_id=str(organisation.id), payload=USAGE_PAYLOAD
        )
        await push_usage_metric(
            organisation_id=str(organisation.id), payload=USAGE_PAYLOAD
        )

    assert client.create_event.await_count == 1
    audit = await UsageEmissionAudit.objects.aget(
        organisation=organisation, idempotency_key=USAGE_KEY
    )
    assert audit.status == UsageEmissionAudit.Status.ACCEPTED
    assert audit.lago_accepted_at is not None


@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
async def test_push_usage_metric_records_rejection(organisation):
    await _link(organisation, lago_wallet_id="w1")
    client = fake_lago_client()
    client.create_event.side_effect = LagoAPIError("bad", status_code=422, body="nope")
    with (
        patch("apps.billing.services.lago.usage.LagoClient", return_value=client),
        pytest.raises(LagoAPIError),
    ):
        await push_usage_metric(
            organisation_id=str(organisation.id), payload=USAGE_PAYLOAD
        )

    audit = await UsageEmissionAudit.objects.aget(idempotency_key=USAGE_KEY)
    assert audit.status == UsageEmissionAudit.Status.REJECTED
    assert audit.last_error == "nope"


@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
def test_outbox_consumer_pushes_usage_through_async_to_sync(organisation):
    async_to_sync(_link)(organisation, lago_wallet_id="w1")
    client = fake_lago_client()
    with patch("apps.billing.services.lago.usage.LagoClient", return_value=client):
        outbox_tasks._on_billing_usage_recorded(
            {"organisation_id": str(organisation.id), "payload": USAGE_PAYLOAD}
        )

    assert client.create_event.await_count == 1


async def test_wallet_transaction_webhook_tops_up_once(organisation):
    await _link(organisation, lago_wallet_id="wallet-abc")

    payload = {
        "webhook_type": "wallet_transaction.created",
        "wallet_transaction": {
            "lago_id": "txn-99",
            "external_customer_id": f"org:{organisation.id}",
            "credit_amount": "150",
            "status": "settled",
        },
    }

    r1 = await handle_lago_webhook(payload)
    r2 = await handle_lago_webhook(payload)
    assert r1["handled"] is True
    assert r2["handled"] is True
    wallet = await OrgCreditWallet.objects.aget(organisation=organisation)
    assert wallet.balance == 150

    assert (
        await CreditLedgerEntry.objects.filter(
            organisation=organisation, idempotency_key="lago:txn-99"
        ).acount()
        == 1
    )


async def test_unsettled_wallet_transaction_does_not_top_up(organisation):
    await _link(organisation, lago_wallet_id="wallet-abc")

    result = await handle_lago_webhook(
        {
            "webhook_type": "wallet_transaction.created",
            "wallet_transaction": {
                "lago_id": "txn-pending",
                "external_customer_id": f"org:{organisation.id}",
                "credit_amount": "150",
                "status": "pending",
            },
        }
    )

    assert result == {
        "handled": False,
        "reason": "wallet_transaction_not_settled",
        "status": "pending",
    }

    assert not await OrgCreditWallet.objects.filter(organisation=organisation).aexists()


@override_settings(DEBUG=False, LAGO_API_URL="", LAGO_API_KEY="")
async def test_top_up_requires_lago_when_not_debug(organisation):
    with pytest.raises(ValidationError):
        await request_top_up(
            organisation=organisation, amount=100, idempotency_key="t1"
        )


@override_settings(DEBUG=True, LAGO_API_URL="", LAGO_API_KEY="")
async def test_top_up_without_lago_never_mints_credits_even_in_debug(organisation):
    with pytest.raises(ValidationError):
        await request_top_up(
            organisation=organisation, amount=50, idempotency_key="grant-1"
        )
    assert not await OrgCreditWallet.objects.filter(organisation=organisation).aexists()


@override_settings(LAGO_API_URL="", LAGO_API_KEY="")
def test_signup_provisioning_task_is_a_noop_without_lago(organisation):
    from workers.billing_tasks import provision_billing_link

    result = provision_billing_link(str(organisation.id))
    assert result == {
        "skipped": "lago_not_configured",
        "organisation_id": str(organisation.id),
    }


@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
def test_signup_provisioning_task_creates_the_wallet_link(organisation):
    from workers.billing_tasks import provision_billing_link

    lago = fake_lago_client(
        create_customer={"customer": {"lago_id": "cust-task"}},
        create_subscription={"subscription": {"lago_id": "sub-task"}},
        create_wallet={"wallet": {"lago_id": "wallet-task"}},
    )
    with patch("apps.billing.services.lago.provision.LagoClient", return_value=lago):
        result = provision_billing_link(str(organisation.id))

    assert result["ok"] is True
    assert result["lago_wallet_id"] == "wallet-task"
    link = BillingCustomerLink.objects.get(organisation=organisation)
    assert link.lago_wallet_id == "wallet-task"


@override_settings(DEBUG=True, LAGO_WEBHOOK_SECRET="")
def test_webhook_signature_allows_debug_without_secret():
    assert verify_lago_signature(body=b"{}", signature_header="") is True


@override_settings(DEBUG=False, LAGO_WEBHOOK_SECRET="lago-secret")
def test_webhook_signature_accepts_lago_base64_hmac():
    body = b'{"webhook_type":"invoice.paid_credit_added"}'
    digest = hmac.new(b"lago-secret", body, hashlib.sha256).digest()
    signature = base64.b64encode(digest).decode("ascii")
    assert verify_lago_signature(body=body, signature_header=signature) is True
    assert (
        verify_lago_signature(body=body, signature_header=f"sha256={signature}") is True
    )
    assert verify_lago_signature(body=body, signature_header="invalid") is False


async def test_hold_after_bridged_top_up(organisation):
    await top_up_credits(
        organisation=organisation,
        amount=25,
        idempotency_key="lago:bridge-1",
        reason=CreditLedgerEntry.Reason.TOP_UP,
    )

    hold = await hold_credits(
        reason=CreditLedgerEntry.Reason.CLOUD_SIM_HOLD,
        organisation=organisation,
        amount=25,
        idempotency_key="hold-1",
        ref_type="cloud_simulation_run",
        ref_id="r1",
    )

    assert hold.delta == -25
    assert (await OrgCreditWallet.objects.aget(organisation=organisation)).balance == 0


async def test_provision_creates_link_once(organisation):
    client = fake_lago_client(
        create_customer={"customer": {"lago_id": "cus-1"}},
        create_subscription={"subscription": {"lago_id": "sub-1"}},
        create_wallet={"wallet": {"lago_id": "wal-1"}},
    )

    link = await provision_organisation_billing(
        organisation=organisation, currency="NGN", client=client
    )
    assert link.lago_customer_id == "cus-1"
    assert link.lago_subscription_id == "sub-1"
    assert link.lago_wallet_id == "wal-1"
    assert link.profile["wallet_threshold"] == 100

    again = await provision_organisation_billing(
        organisation=organisation, client=client
    )
    assert again.pk == link.pk
    assert client.create_customer.await_count == 1


async def test_provision_tolerates_existing_subscription(organisation):
    client = fake_lago_client(
        create_customer={"customer": {"lago_id": "cus-1"}},
        create_wallet={"wallet": {"lago_id": "wal-1"}},
    )
    client.create_subscription.side_effect = LagoAPIError(
        "exists", status_code=422, body="taken"
    )
    link = await provision_organisation_billing(
        organisation=organisation, client=client
    )
    assert link.lago_wallet_id == "wal-1"
    assert link.lago_subscription_id == ""
