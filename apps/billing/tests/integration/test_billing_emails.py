"""Billing receipts, invoices and wallet alerts, plus the reminder sweeps."""

from datetime import timedelta

import pytest
from asgiref.sync import async_to_sync
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from apps.billing.models import BillingPaymentIntent
from apps.billing.services import events as billing_events
from apps.common.outbox import OutboxEvent
from apps.identity.models import OrganisationMembership, User
from apps.notifications.messaging.email.handlers.console_sender import (
    outbox as email_outbox,
)
from apps.notifications.messaging.listeners.registry import dispatch_event
from apps.notifications.models import MessageLog
from testkit import factories
from testkit.mfa import enroll_totp
from workers import reminder_tasks

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _console():
    cache.clear()
    email_outbox.clear()

    with override_settings(
        EMAIL_PROVIDER="console", FRONTEND_URL="https://app.kora.test"
    ):
        yield

    cache.clear()


async def _drain(event_type: str) -> list[OutboxEvent]:
    rows = [row async for row in OutboxEvent.objects.filter(event_type=event_type)]
    for row in rows:
        await dispatch_event(row.envelope())

    return rows


def _recipients() -> list[str]:
    return sorted(message.recipient_list[0] for message in email_outbox)


def _intent_fields(organisation, count: int, **fields) -> dict:
    defaults = dict(
        organisation=organisation,
        lago_invoice_id="inv_123",
        reference=f"ref-{count + 1}",
        amount_cents=12_500_000,
        currency="NGN",
        authorization_url="https://checkout.paystack.test/abc",
    )

    defaults.update(fields)
    return defaults


def _intent(organisation, **fields) -> BillingPaymentIntent:
    count = BillingPaymentIntent.objects.count()
    return BillingPaymentIntent.objects.create(
        **_intent_fields(organisation, count, **fields)
    )


async def _aintent(organisation, **fields) -> BillingPaymentIntent:
    count = await BillingPaymentIntent.objects.acount()
    return await BillingPaymentIntent.objects.acreate(
        **_intent_fields(organisation, count, **fields)
    )


async def _ateam(organisation):
    owner = await factories.UserFactory.create(
        email="owner@northstar.ng", full_name="Ada Owner"
    )
    finance = await factories.UserFactory.create(
        email="finance@northstar.ng", full_name="Tunde Finance"
    )
    agent = await factories.UserFactory.create(email="agent@northstar.ng")
    for user, role in (
        (owner, OrganisationMembership.Role.OWNER),
        (finance, OrganisationMembership.Role.FINANCE_APPROVER),
        (agent, OrganisationMembership.Role.AGENT),
    ):
        await factories.MembershipFactory.create(
            organisation=organisation, user=user, role=role
        )

    return owner, finance, agent


def _team(organisation):
    return async_to_sync(_ateam)(organisation)


async def test_receipt_goes_to_billing_email(organisation):
    await _ateam(organisation)
    organisation.billing_email = "accounts@northstar.ng"
    await organisation.asave(update_fields=["billing_email"])
    intent = await _aintent(organisation)
    await billing_events.payment_succeeded(
        intent, {"authorization": {"card_type": "visa ", "last4": "4081"}}
    )
    await _drain("billing.payment_succeeded")
    assert _recipients() == ["accounts@northstar.ng"]
    message = email_outbox[-1]
    assert message.subject.startswith("Payment received")
    assert "Visa •••• 4081" in message.text
    assert intent.reference in message.text


async def test_billing_mail_falls_back_to_owners_and_finance(organisation):
    await _ateam(organisation)
    await billing_events.payment_failed(
        await _aintent(organisation), {"gateway_response": "Declined"}
    )
    await _drain("billing.payment_failed")
    assert _recipients() == ["finance@northstar.ng", "owner@northstar.ng"]
    assert "Declined" in email_outbox[-1].text
    assert "https://checkout.paystack.test/abc" in email_outbox[-1].text


async def test_receipts_are_sent_once(organisation):
    await _ateam(organisation)
    await billing_events.payment_succeeded(await _aintent(organisation), {})
    await _drain("billing.payment_succeeded")
    await _drain("billing.payment_succeeded")
    assert len(email_outbox) == 2


async def test_invoice_ready_records_number(organisation):
    await _ateam(organisation)
    intent = await _aintent(organisation)
    await billing_events.invoice_ready(
        intent, {"number": "KORA-2026-0042", "payment_due_date": "2026-11-30"}
    )
    await intent.arefresh_from_db()
    assert intent.provider_payload["invoice_number"] == "KORA-2026-0042"
    await _drain("billing.invoice_ready")
    assert "KORA-2026-0042" in email_outbox[-1].subject
    assert "KORA-2026-0042" in email_outbox[-1].text


async def test_credits_topped_up_email(organisation):
    await _ateam(organisation)

    await billing_events.credits_topped_up(
        organisation=organisation,
        credits_added=5000,
        balance=7250,
        reference="topup-1",
        ledger_id=organisation.id,
    )

    await _drain("billing.credits_topped_up")
    assert email_outbox[-1].subject.startswith("5,000 credits")
    assert "7,250" in email_outbox[-1].text


@override_settings(BILLING_LOW_BALANCE_THRESHOLD=100)
async def test_low_balance_alert_is_debounced(organisation):
    await _ateam(organisation)
    assert not await billing_events.check_low_balance(
        organisation=organisation, balance=500, wallet_id=organisation.id
    )
    assert await billing_events.check_low_balance(
        organisation=organisation, balance=40, wallet_id=organisation.id
    )
    assert not await billing_events.check_low_balance(
        organisation=organisation, balance=10, wallet_id=organisation.id
    )
    assert (
        await OutboxEvent.objects.filter(event_type="billing.low_balance").acount() == 1
    )
    await _drain("billing.low_balance")
    assert "low" in email_outbox[-1].subject.lower()


async def test_ai_messaging_notice_goes_to_owners_and_admins(organisation):
    organisation.billing_email = "accounts@example.com"
    await organisation.asave()
    owner = await factories.MembershipFactory.create(
        organisation=organisation, role="owner"
    )
    admin = await factories.MembershipFactory.create(
        organisation=organisation, role="admin"
    )
    await factories.MembershipFactory.create(organisation=organisation, role="agent")

    for percent in (80, 100):
        await billing_events.ai_messaging_allowance(
            organisation=organisation,
            counter_id=organisation.id,
            percent=percent,
            used=percent * 150,
            included=15_000,
        )

    await _drain("billing.ai_messaging_allowance")

    assert _recipients() == sorted([owner.user.email, admin.user.email] * 2)
    assert len({message.subject for message in email_outbox}) == 2


def test_unpaid_invoice_reminders_by_stage(organisation):
    _team(organisation)
    recent = _intent(organisation, reference="fresh")
    three_days = _intent(organisation, reference="three", lago_invoice_id="inv_3")
    week = _intent(organisation, reference="seven", lago_invoice_id="inv_7")

    paid = _intent(
        organisation,
        reference="paid",
        lago_invoice_id="inv_paid",
        status=BillingPaymentIntent.Status.SUCCEEDED,
    )

    now = timezone.now()
    BillingPaymentIntent.objects.filter(pk=three_days.pk).update(
        created_at=now - timedelta(days=4)
    )
    BillingPaymentIntent.objects.filter(pk__in=[week.pk, paid.pk]).update(
        created_at=now - timedelta(days=8)
    )

    assert reminder_tasks.send_unpaid_invoice_reminders() == 2

    dedupe_keys = set(
        MessageLog.objects.filter(
            template="billing/invoice_unpaid_reminder"
        ).values_list("dedupe_key", flat=True)
    )

    assert any(key.startswith("invoice-unpaid:inv_3:3") for key in dedupe_keys)
    assert any(key.startswith("invoice-unpaid:inv_7:7") for key in dedupe_keys)
    assert not any(
        key.startswith(f"invoice-unpaid:{recent.lago_invoice_id}:")
        for key in dedupe_keys
    )
    sent = len(email_outbox)

    reminder_tasks.send_unpaid_invoice_reminders()
    assert len(email_outbox) == sent


def test_invitation_reminder_and_expiry_notice(organisation):
    admin = factories.UserFactory()
    factories.MembershipFactory(
        organisation=organisation, user=admin, role=OrganisationMembership.Role.ADMIN
    )
    now = timezone.now()
    for email, age in (
        ("fresh@example.com", timedelta(hours=2)),
        ("waiting@example.com", timedelta(hours=50)),
        ("expiring@example.com", timedelta(days=6, hours=2)),
        ("expired@example.com", timedelta(days=9)),
    ):
        invitee = factories.UserFactory(email=email)
        membership = factories.MembershipFactory(
            organisation=organisation,
            user=invitee,
            status=OrganisationMembership.Status.INVITED,
            invitation_token=f"tok-{email}",
        )

        OrganisationMembership.objects.filter(pk=membership.pk).update(
            invited_at=now - age
        )

    with override_settings(INVITATION_TTL_DAYS=7):
        assert reminder_tasks.send_invitation_reminders() == 2

    assert _recipients() == ["expiring@example.com", "waiting@example.com"]


def test_mfa_nudge_targets_users_without_mfa_once_a_week(organisation):
    now = timezone.now()
    plain = factories.UserFactory(email="plain@example.com")
    secured = factories.UserFactory(email="secured@example.com")
    snoozed = factories.UserFactory(email="snoozed@example.com")
    for user in (plain, secured, snoozed):
        factories.MembershipFactory(organisation=organisation, user=user)

    enroll_totp(secured)
    User.objects.filter(pk__in=[plain.pk, secured.pk, snoozed.pk]).update(
        created_at=now - timedelta(days=10)
    )
    User.objects.filter(pk=snoozed.pk).update(
        mfa_prompt_snoozed_until=now + timedelta(days=3)
    )

    assert reminder_tasks.send_mfa_setup_nudges() == 1
    assert _recipients() == ["plain@example.com"]
    assert reminder_tasks.send_mfa_setup_nudges() == 0
    assert len(email_outbox) == 1
