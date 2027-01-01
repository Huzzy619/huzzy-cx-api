"""Prepaid credit wallet helpers.

The balance-changing functions are ``atomic_core`` units: ``await`` them from
async code, or call ``.sync`` from inside another sync transaction. Each one
locks the organisation's wallet row before checking its idempotency key, so
concurrent requests with the same key apply once.
"""

from apps.billing.models import (
    BillingPaymentIntent,
    CreditLedgerEntry,
    OrgCreditWallet,
)
from apps.billing.services import events as billing_events
from apps.common.db import atomic_core
from apps.common.exceptions import InsufficientCreditsError, ValidationError
from apps.organisations.models import Organisation


async def get_or_create_wallet(*, organisation: Organisation) -> OrgCreditWallet:
    wallet, _ = await OrgCreditWallet.objects.aget_or_create(organisation=organisation)
    return wallet


async def credits_snapshot(*, organisation: Organisation) -> dict:
    from apps.messaging.services.text_agent.usage import allowance_for
    from apps.telephony.services.setup.capabilities import whatsapp_voice_settings_for

    wallet = await get_or_create_wallet(organisation=organisation)
    messaging = await allowance_for(organisation.pk)

    return {
        "balance": wallet.balance,
        "ai_messaging": {"used": messaging.used, "included": messaging.included},
        "whatsapp_voice": whatsapp_voice_settings_for(organisation),
        "message": (
            "WhatsApp voice uses credits, and so does AI messaging beyond your plan. "
            "Browser test calls and chat tests are included at no credit cost."
        ),
    }


def _locked_wallet(organisation: Organisation) -> OrgCreditWallet:
    OrgCreditWallet.objects.get_or_create(organisation=organisation)
    return OrgCreditWallet.objects.select_for_update().get(organisation=organisation)


def _entry_for_key(
    organisation: Organisation, idempotency_key: str
) -> CreditLedgerEntry | None:
    return CreditLedgerEntry.objects.filter(
        organisation=organisation, idempotency_key=idempotency_key
    ).first()


def _release_of(
    organisation: Organisation, hold: CreditLedgerEntry
) -> CreditLedgerEntry | None:
    return CreditLedgerEntry.objects.filter(
        organisation=organisation, metadata__hold_id=str(hold.id), delta__gt=0
    ).first()


def _retire_released_hold(organisation: Organisation, hold: CreditLedgerEntry) -> None:
    """Rename the keys of a released hold and its closing entries.

    The same request can then debit again, and the new hold is found under the
    same key. Amounts and balances are not touched.
    """

    closing = CreditLedgerEntry.objects.filter(
        organisation=organisation, metadata__hold_id=str(hold.id)
    )
    for entry in [hold, *closing]:
        entry.idempotency_key = f"{entry.idempotency_key[:200]}:released:{entry.id}"
        entry.save(update_fields=["idempotency_key", "updated_at"])


@atomic_core
def top_up_credits(
    *,
    organisation: Organisation,
    amount: int,
    idempotency_key: str,
    reason: str = CreditLedgerEntry.Reason.TOP_UP,
    metadata: dict | None = None,
) -> OrgCreditWallet:
    if amount <= 0:
        raise ValidationError("Top-up amount must be positive.")
    if not idempotency_key:
        raise ValidationError("idempotency_key is required.")

    wallet = _locked_wallet(organisation)

    if _entry_for_key(organisation, idempotency_key) is not None:
        return wallet

    wallet.balance += amount
    wallet.save(update_fields=["balance", "updated_at"])

    entry = CreditLedgerEntry.objects.create(
        organisation=organisation,
        delta=amount,
        balance_after=wallet.balance,
        reason=reason,
        idempotency_key=idempotency_key,
        ref_type="top_up",
        metadata=metadata or {},
    )

    if reason == CreditLedgerEntry.Reason.TOP_UP:
        billing_events.credits_topped_up.sync(
            organisation=organisation,
            credits_added=amount,
            balance=wallet.balance,
            reference=idempotency_key,
            ledger_id=entry.id,
        )

    return wallet


def paid_top_up_grant(intent: BillingPaymentIntent) -> dict | None:
    """``top_up_credits`` arguments for a paid top-up.

    None until the Lago wallet transaction is linked to the intent.
    """

    credits = intent.top_up.get("credits")
    wallet_transaction_id = intent.top_up.get("lago_wallet_transaction_id")
    if not (
        isinstance(credits, int)
        and credits > 0
        and isinstance(wallet_transaction_id, str)
        and wallet_transaction_id
    ):
        return None

    return {
        "amount": credits,
        "idempotency_key": f"lago:{wallet_transaction_id}",
        "metadata": {
            "source": "paystack_payment",
            "lago_tx_id": wallet_transaction_id,
            "payment_reference": intent.reference,
        },
    }


@atomic_core
def hold_credits(
    *,
    organisation: Organisation,
    amount: int,
    idempotency_key: str,
    ref_type: str,
    ref_id: str,
    metadata: dict | None = None,
    reason: str,
    insufficient_message: str = "Insufficient credits. Top up and try again.",
) -> CreditLedgerEntry:
    """Debit credits as a hold. Idempotent on organisation + key.

    A hold that has since been released is free, so asking again debits again.
    """

    if amount <= 0:
        raise ValidationError("Hold amount must be positive.")

    wallet = _locked_wallet(organisation)
    existing = _entry_for_key(organisation, idempotency_key)
    if existing is not None and _release_of(organisation, existing) is None:
        return existing

    if wallet.balance < amount:
        raise InsufficientCreditsError(
            insufficient_message,
            balance=wallet.balance,
            required=amount,
        )

    if existing is not None:
        _retire_released_hold(organisation, existing)

    wallet.balance -= amount
    wallet.save(update_fields=["balance", "updated_at"])
    billing_events.check_low_balance.sync(
        organisation=organisation, balance=wallet.balance, wallet_id=wallet.id
    )

    return CreditLedgerEntry.objects.create(
        organisation=organisation,
        delta=-amount,
        balance_after=wallet.balance,
        reason=reason,
        idempotency_key=idempotency_key,
        ref_type=ref_type,
        ref_id=ref_id,
        metadata=metadata or {},
    )


@atomic_core
def spend_up_to(
    *,
    organisation: Organisation,
    amount: int,
    idempotency_key: str,
    ref_type: str,
    ref_id: str,
    reason: str,
) -> int:
    """Debit work that is already done, never below zero. Returns what was taken."""

    wallet = _locked_wallet(organisation)
    existing = _entry_for_key(organisation, idempotency_key)
    if existing is not None:
        return -existing.delta

    taken = min(amount, max(0, wallet.balance))
    if taken <= 0:
        return 0

    wallet.balance -= taken
    wallet.save(update_fields=["balance", "updated_at"])
    billing_events.check_low_balance.sync(
        organisation=organisation, balance=wallet.balance, wallet_id=wallet.id
    )

    CreditLedgerEntry.objects.create(
        organisation=organisation,
        delta=-taken,
        balance_after=wallet.balance,
        reason=reason,
        idempotency_key=idempotency_key,
        ref_type=ref_type,
        ref_id=ref_id,
    )

    return taken


@atomic_core
def settle_hold(
    *,
    organisation: Organisation,
    hold: CreditLedgerEntry,
    idempotency_key: str,
    reason: str,
) -> CreditLedgerEntry:
    """Mark a hold as settled (no further balance change)."""

    wallet = _locked_wallet(organisation)
    existing = _entry_for_key(organisation, idempotency_key)
    if existing is not None:
        return existing

    return CreditLedgerEntry.objects.create(
        organisation=organisation,
        delta=0,
        balance_after=wallet.balance,
        reason=reason,
        idempotency_key=idempotency_key,
        ref_type=hold.ref_type,
        ref_id=hold.ref_id,
        metadata={"hold_id": str(hold.id)},
    )


@atomic_core
def release_hold(
    *,
    organisation: Organisation,
    hold: CreditLedgerEntry,
    idempotency_key: str,
    reason: str,
) -> CreditLedgerEntry:
    """Refund a hold back to the wallet, once."""

    wallet = _locked_wallet(organisation)
    existing = _release_of(organisation, hold) or _entry_for_key(
        organisation, idempotency_key
    )
    if existing is not None:
        return existing

    wallet.balance += abs(hold.delta)
    wallet.save(update_fields=["balance", "updated_at"])

    return CreditLedgerEntry.objects.create(
        organisation=organisation,
        delta=abs(hold.delta),
        balance_after=wallet.balance,
        reason=reason,
        idempotency_key=idempotency_key,
        ref_type=hold.ref_type,
        ref_id=hold.ref_id,
        metadata={"hold_id": str(hold.id)},
    )


REASON_LABELS = {
    CreditLedgerEntry.Reason.TOP_UP: "Top up",
    CreditLedgerEntry.Reason.GRANT: "Grant",
    CreditLedgerEntry.Reason.AI_MESSAGING: "AI messaging",
    CreditLedgerEntry.Reason.CLOUD_SIM_HOLD: "Cloud simulation hold",
    CreditLedgerEntry.Reason.CLOUD_SIM_SETTLE: "Cloud simulation settled",
    CreditLedgerEntry.Reason.CLOUD_SIM_RELEASE: "Cloud simulation released",
    CreditLedgerEntry.Reason.WHATSAPP_VOICE_HOLD: "WhatsApp voice hold",
    CreditLedgerEntry.Reason.WHATSAPP_VOICE_SETTLE: "WhatsApp voice settled",
    CreditLedgerEntry.Reason.WHATSAPP_VOICE_RELEASE: "WhatsApp voice released",
}


def ledger_entry_direction(delta: int) -> str:
    if delta > 0:
        return "credit"
    if delta < 0:
        return "debit"

    return "neutral"


def serialize_ledger_entry(entry: CreditLedgerEntry) -> dict:
    return {
        "id": str(entry.id),
        "delta": entry.delta,
        "balance_after": entry.balance_after,
        "reason": entry.reason,
        "reason_label": REASON_LABELS.get(
            CreditLedgerEntry.Reason(entry.reason),
            entry.reason.replace("_", " ").title(),
        ),
        "direction": ledger_entry_direction(entry.delta),
        "ref_type": entry.ref_type or "",
        "ref_id": entry.ref_id or "",
        "created_at": entry.created_at.isoformat(),
        "metadata": entry.metadata or {},
    }


def ledger_entries_queryset(
    *,
    organisation: Organisation,
    reason: str | None = None,
    direction: str | None = None,
):
    qs = CreditLedgerEntry.objects.filter(organisation=organisation)

    if reason:
        qs = qs.filter(reason=reason)

    if direction == "credit":
        qs = qs.filter(delta__gt=0)
    elif direction == "debit":
        qs = qs.filter(delta__lt=0)
    elif direction == "neutral":
        qs = qs.filter(delta=0)

    return qs.order_by("-created_at", "-id")
