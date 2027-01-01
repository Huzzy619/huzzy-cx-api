from datetime import UTC, timedelta
from unittest.mock import patch

import pytest
from asgiref.sync import async_to_sync
from django.test import override_settings
from django.utils import timezone

from apps.billing.lago_client import LagoAPIError
from apps.billing.models import BillingCustomerLink, BillingPaymentIntent
from apps.billing.plan_catalog import LEGACY_PLAN, plan_for_code
from apps.billing.services.lago.webhooks import handle_lago_webhook
from apps.billing.services.plans.entitlements import plan_allows
from apps.billing.services.plans.seat_charges import compute_seat_charges
from apps.billing.services.plans.subscriptions import (
    cancel_subscription,
    change_plan,
    keep_subscription,
    reconcile_paid_subscription_invoice,
    sync_subscription_seats,
)
from apps.common.exceptions import InvalidTransitionError, PermissionDeniedError
from apps.identity.models import OrganisationMembership
from apps.identity.services.people.membership import _assert_seat_available
from apps.messaging.services.connect import connect_channel
from testkit import factories
from testkit.billing import fake_lago_client

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


def test_plan_entitlements_match_the_selected_tiers():
    # Developer API and webhooks are available on every plan, including Free.
    assert plan_allows(plan_code=LEGACY_PLAN.code, entitlement="developer_api")
    assert plan_allows(plan_code=LEGACY_PLAN.code, entitlement="webhooks")
    assert plan_allows(plan_code="kora_starter_monthly", entitlement="developer_api")
    assert plan_allows(
        plan_code="kora_starter_monthly", entitlement="whatsapp_messaging"
    )
    assert not plan_allows(plan_code="kora_starter_monthly", entitlement="all_channels")
    assert plan_allows(plan_code="kora_business_yearly", entitlement="webhooks")
    assert plan_for_code("kora_enterprise_monthly").max_seats is None


def test_compute_seat_charges_uses_kora_catalog_not_lago():
    monthly = compute_seat_charges(plan_code="kora_starter_monthly", seat_count=4)
    assert monthly == {
        "plan_code": "kora_starter_monthly",
        "units": 4,
        "unit_amount_cents": 3_800_000,
        "period_months": 1,
        "amount_cents": 15_200_000,
    }

    yearly = compute_seat_charges(plan_code="kora_starter_yearly", seat_count=2)
    assert yearly["period_months"] == 12
    assert yearly["amount_cents"] == 2 * 3_200_000 * 12
    free = compute_seat_charges(plan_code="kora_default", seat_count=3)
    assert free["amount_cents"] == 0


@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
async def test_sync_subscription_seats_is_noop(organisation):
    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        plan_code="kora_starter_monthly",
    )

    client = fake_lago_client()
    with patch(
        "apps.billing.services.plans.subscriptions.LagoClient",
        return_value=client,
    ):
        await sync_subscription_seats(organisation_id=organisation.id)

    assert client.update_subscription_fixed_charge.await_count == 0
    assert client.get_subscription.await_count == 0


def test_free_workspace_seat_cap_blocks_inviting_a_second_member(organisation):
    async_to_sync(factories.MembershipFactory.create)(
        organisation=organisation,
        role=OrganisationMembership.Role.OWNER,
        status=OrganisationMembership.Status.ACTIVE,
    )

    link = BillingCustomerLink.objects.create(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        plan_code=LEGACY_PLAN.code,
    )

    with pytest.raises(InvalidTransitionError, match="no available seats"):
        _assert_seat_available(organisation_id=organisation.id)

    link.plan_code = "kora_starter_monthly"
    link.save(update_fields=["plan_code"])
    _assert_seat_available(organisation_id=organisation.id)


async def test_starter_cannot_connect_custom_webchat(organisation, contact_centre):
    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        plan_code="kora_starter_monthly",
    )

    with pytest.raises(PermissionDeniedError, match="not included"):
        await connect_channel(
            organisation_id=organisation.id,
            contact_centre_id=contact_centre.id,
            provider_type="generic_webhook",
            name="QA custom chat",
            outbound_url="https://example.invalid/messages",
        )


@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
async def test_plan_change_is_idempotent_and_requires_verified_invoice(
    organisation,
):
    old_external_id = f"org:{organisation.id}:default"
    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=old_external_id,
        lago_wallet_id="wallet-1",
        plan_code=LEGACY_PLAN.code,
        subscription_status="active",
    )

    remote_subscriptions = {
        old_external_id: {
            "status": "active",
            "plan": {"code": LEGACY_PLAN.code},
            "current_billing_period_ending_at": (
                timezone.now() + timedelta(days=30)
            ).isoformat(),
        }
    }

    async def get_subscription(*, external_id):
        if external_id not in remote_subscriptions:
            raise LagoAPIError("not found", status_code=404)
        return {"subscription": remote_subscriptions[external_id]}

    async def create_subscription(**payload):
        row = {
            "status": "pending",
            "plan": {"code": payload["plan_code"]},
            "current_billing_period_ending_at": None,
        }

        remote_subscriptions[payload["external_id"]] = row
        return {"subscription": row}

    client = fake_lago_client()
    client.get_subscription.side_effect = get_subscription
    client.create_subscription.side_effect = create_subscription
    client.list_invoices.return_value = {"invoices": []}

    with patch(
        "apps.billing.services.paystack.checkout.ensure_subscription_checkout",
        return_value=None,
    ):
        await change_plan(
            organisation=organisation,
            plan_code="kora_starter_monthly",
            idempotency_key="starter-upgrade-1",
            client=client,
        )

    assert client.update_subscription_fixed_charge.await_count == 0
    link = await BillingCustomerLink.objects.aget(organisation=organisation)
    pending_external_id = link.pending_subscription_external_id
    assert pending_external_id
    assert link.pending_change_status == "awaiting_payment"
    assert link.plan_code == LEGACY_PLAN.code
    assert plan_allows(plan_code=link.plan_code, entitlement="developer_api") is True

    with patch(
        "apps.billing.services.paystack.checkout.ensure_subscription_checkout",
        return_value=None,
    ):
        await change_plan(
            organisation=organisation,
            plan_code="kora_starter_monthly",
            idempotency_key="starter-upgrade-1",
            client=client,
        )

    assert client.create_subscription.await_count == 1

    intent = await BillingPaymentIntent.objects.acreate(
        organisation=organisation,
        purpose=BillingPaymentIntent.Purpose.INVOICE,
        lago_invoice_id="invoice-plan-1",
        reference="payment-plan-1",
        status=BillingPaymentIntent.Status.SUCCEEDED,
        provider_payload={
            "lago_subscription_external_ids": [pending_external_id],
        },
    )

    with patch(
        "apps.billing.services.plans.subscriptions.LagoClient",
        return_value=client,
    ):
        activated = await reconcile_paid_subscription_invoice(
            organisation_id=organisation.id,
            lago_invoice_id=intent.lago_invoice_id,
        )

    assert activated is False
    link = await BillingCustomerLink.objects.aget(organisation=organisation)
    assert link.plan_code == LEGACY_PLAN.code

    intent.provider_payload = {
        "verify": {"status": "success"},
        "lago_subscription_external_ids": [pending_external_id],
    }
    await intent.asave(update_fields=["provider_payload", "updated_at"])
    remote_subscriptions[pending_external_id]["status"] = "active"

    with patch(
        "apps.billing.services.plans.subscriptions.LagoClient",
        return_value=client,
    ):
        activated = await reconcile_paid_subscription_invoice(
            organisation_id=organisation.id,
            lago_invoice_id=intent.lago_invoice_id,
        )

    assert activated is True
    link = await BillingCustomerLink.objects.aget(organisation=organisation)
    assert link.plan_code == "kora_starter_monthly"
    assert link.pending_subscription_external_id == ""
    assert plan_allows(plan_code=link.plan_code, entitlement="developer_api") is True


async def test_subscription_termination_webhook_reverts_to_free_plan(organisation):
    external_id = f"org:{organisation.id}:default"
    link = await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=external_id,
        plan_code="kora_business_monthly",
    )

    result = await handle_lago_webhook(
        {
            "webhook_type": "subscription.terminated",
            "subscription": {"external_id": external_id},
        }
    )

    assert result == {
        "handled": True,
        "action": "reconcile_terminated_subscription",
        "external_subscription_id": external_id,
        "subscription_reconciled": True,
    }

    await link.arefresh_from_db()
    assert link.plan_code == LEGACY_PLAN.code
    assert link.subscription_status == "terminated"


@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
async def test_downgrade_is_scheduled_for_current_period_end(organisation):
    external_id = f"org:{organisation.id}:default"
    period_end = timezone.now() + timedelta(days=30)

    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=external_id,
        lago_wallet_id="wallet-1",
        plan_code="kora_business_monthly",
        subscription_status="active",
    )

    remote_subscriptions = {
        external_id: {
            "status": "active",
            "plan": {"code": "kora_business_monthly"},
            "current_billing_period_ending_at": period_end.isoformat(),
        }
    }

    async def get_subscription(*, external_id):
        if external_id not in remote_subscriptions:
            raise LagoAPIError("not found", status_code=404)
        return {"subscription": remote_subscriptions[external_id]}

    async def create_subscription(**payload):
        row = {
            "status": "pending",
            "plan": {"code": payload["plan_code"]},
            "current_billing_period_ending_at": None,
        }

        remote_subscriptions[payload["external_id"]] = row
        return {"subscription": row}

    client = fake_lago_client()
    client.get_subscription.side_effect = get_subscription
    client.create_subscription.side_effect = create_subscription
    client.update_subscription.return_value = {}

    await change_plan(
        organisation=organisation,
        plan_code="kora_starter_monthly",
        idempotency_key="starter-downgrade-1",
        client=client,
    )

    assert client.update_subscription_fixed_charge.await_count == 0

    link = await BillingCustomerLink.objects.aget(organisation=organisation)
    assert link.plan_code == "kora_business_monthly"
    assert link.pending_plan_code == "kora_starter_monthly"
    assert link.pending_change_status == "scheduled"
    assert client.update_subscription.await_args.kwargs["ending_at"] == (
        period_end.astimezone(UTC).isoformat().replace("+00:00", "Z")
    )


@override_settings(LAGO_API_URL="http://lago.test", LAGO_API_KEY="key")
async def test_cancel_and_keep_subscription_use_period_end(organisation):
    external_id = f"org:{organisation.id}:default"
    period_end = timezone.now() + timedelta(days=30)

    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=external_id,
        plan_code="kora_starter_monthly",
        subscription_status="active",
    )

    client = fake_lago_client(
        get_subscription={
            "subscription": {
                "status": "active",
                "plan": {"code": "kora_starter_monthly"},
                "current_billing_period_ending_at": period_end.isoformat(),
            }
        }
    )

    cancelled = await cancel_subscription(
        organisation=organisation,
        client=client,
    )
    assert cancelled["cancel_at_period_end"] is True
    link = await BillingCustomerLink.objects.aget(organisation=organisation)
    assert link.cancel_at_period_end is True
    assert client.update_subscription.await_args.kwargs["ending_at"] == (
        period_end.astimezone(UTC).isoformat().replace("+00:00", "Z")
    )

    kept = await keep_subscription(organisation=organisation, client=client)
    assert kept["cancel_at_period_end"] is False
    await link.arefresh_from_db()
    assert link.cancel_at_period_end is False
    assert client.update_subscription.await_args.kwargs["ending_at"] is None
