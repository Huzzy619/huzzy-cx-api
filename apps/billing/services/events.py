"""Billing outbox events that drive receipts, invoices and wallet alerts.

Each event is an ``atomic_core``: ``await`` it from async code, or call
``.sync`` from the core whose state change it records.
"""

from django.conf import settings
from django.utils import timezone

from apps.billing.models import BillingCustomerLink, BillingPaymentIntent
from apps.common.cache import cache
from apps.common.db import atomic_core
from apps.common.outbox import write_outbox_event

LOW_BALANCE_DEBOUNCE_SECONDS = 24 * 60 * 60


def _payment_method(data: dict) -> str:
    authorization = data.get("authorization") or {}
    brand = str(authorization.get("card_type") or authorization.get("brand") or "")
    last4 = str(authorization.get("last4") or "")
    if brand and last4:
        return f"{brand.strip().title()} •••• {last4}"

    return str(data.get("channel") or "").replace("_", " ").title()


def _intent_payload(intent: BillingPaymentIntent) -> dict:
    return {
        "reference": intent.reference,
        "purpose": intent.purpose,
        "amount_cents": intent.amount_cents,
        "currency": intent.currency,
        "invoice_id": intent.lago_invoice_id,
    }


@atomic_core
def payment_succeeded(intent: BillingPaymentIntent, data: dict | None = None) -> None:
    if intent.organisation_id is None:
        return

    data = data or {}
    write_outbox_event(
        organisation=intent.organisation,
        aggregate_type="BillingPaymentIntent",
        aggregate_id=intent.id,
        event_type="billing.payment_succeeded",
        payload={
            **_intent_payload(intent),
            "paid_at": data.get("paid_at") or timezone.now().isoformat(),
            "payment_method": _payment_method(data),
        },
    )


@atomic_core
def payment_failed(intent: BillingPaymentIntent, data: dict | None = None) -> None:
    if intent.organisation_id is None:
        return

    data = data or {}
    write_outbox_event(
        organisation=intent.organisation,
        aggregate_type="BillingPaymentIntent",
        aggregate_id=intent.id,
        event_type="billing.payment_failed",
        payload={
            **_intent_payload(intent),
            "reason": str(data.get("gateway_response") or data.get("message") or ""),
            "retry_url": intent.authorization_url or "",
        },
    )


@atomic_core
def invoice_ready(intent: BillingPaymentIntent, invoice: dict) -> None:
    """Announce that an invoice can be paid, and keep its number for later messages.

    Payments with no organisation, such as a public checkout, have nobody to tell.
    """

    if intent.organisation_id is None:
        return

    number = str(invoice.get("number") or "")
    if number and (intent.provider_payload or {}).get("invoice_number") != number:
        intent.provider_payload = {
            **(intent.provider_payload or {}),
            "invoice_number": number,
        }
        intent.save(update_fields=["provider_payload", "updated_at"])

    write_outbox_event(
        organisation=intent.organisation,
        aggregate_type="BillingPaymentIntent",
        aggregate_id=intent.id,
        event_type="billing.invoice_ready",
        payload={
            **_intent_payload(intent),
            "invoice_number": number,
            "due_date": invoice.get("payment_due_date") or "",
            "pay_url": intent.authorization_url or "",
        },
    )


@atomic_core
def credits_topped_up(
    *, organisation, credits_added: int, balance: int, reference: str, ledger_id
) -> None:
    write_outbox_event(
        organisation=organisation,
        aggregate_type="CreditLedgerEntry",
        aggregate_id=ledger_id,
        event_type="billing.credits_topped_up",
        payload={
            "credits_added": credits_added,
            "balance": balance,
            "reference": reference,
        },
    )


def low_balance_threshold(organisation) -> int:
    link = BillingCustomerLink.objects.filter(organisation=organisation).first()
    profile = link.profile if link and isinstance(link.profile, dict) else {}
    value = profile.get("wallet_threshold")
    if value is None:
        value = getattr(settings, "BILLING_LOW_BALANCE_THRESHOLD", 100)

    try:
        return int(value)
    except TypeError, ValueError:
        return 0


@atomic_core
def check_low_balance(*, organisation, balance: int, wallet_id) -> bool:
    """Emit ``billing.low_balance`` at most once a day while under threshold."""

    threshold = low_balance_threshold(organisation)
    if threshold <= 0 or balance >= threshold:
        return False

    if not cache.add(
        f"billing:low-balance:{organisation.pk}",
        1,
        timeout=LOW_BALANCE_DEBOUNCE_SECONDS,
    ):
        return False

    write_outbox_event(
        organisation=organisation,
        aggregate_type="OrgCreditWallet",
        aggregate_id=wallet_id,
        event_type="billing.low_balance",
        payload={"balance": balance, "threshold": threshold},
    )

    return True


@atomic_core
def ai_messaging_allowance(
    *, organisation, counter_id, percent: int, used: int, included: int
) -> None:
    """The workspace has used ``percent`` of this month's AI messaging credits."""

    write_outbox_event(
        organisation=organisation,
        aggregate_type="WorkspaceUsageCounter",
        aggregate_id=counter_id,
        event_type="billing.ai_messaging_allowance",
        payload={"percent": percent, "used": used, "included": included},
    )
