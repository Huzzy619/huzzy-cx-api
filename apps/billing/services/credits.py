"""Credit wallet helpers for Cloud simulation gating.

The balance-changing functions are ``atomic_core`` units: ``await`` them from
async code, or call ``.sync`` from inside another sync transaction. Each one
locks the organisation's wallet row before checking its idempotency key, so
concurrent requests with the same key apply once.
"""

from django.conf import settings

from apps.billing.models import CreditLedgerEntry, OrgCreditWallet
from apps.billing.services import events as billing_events
from apps.common.db import atomic_core
from apps.common.exceptions import InsufficientCreditsError, ValidationError
from apps.organisations.models import Organisation

DEFAULT_CREDITS_PER_TEXT = 25
DEFAULT_CREDITS_PER_AUDIO = 80


def cloud_simulations_platform_enabled() -> bool:
    return bool(getattr(settings, "CLOUD_SIMULATIONS_PLATFORM_ENABLED", False))


def cloud_settings_for(organisation: Organisation) -> dict:
    meta = organisation.metadata if isinstance(organisation.metadata, dict) else {}
    cloud_raw = meta.get("cloud_simulations")
    cloud = cloud_raw if isinstance(cloud_raw, dict) else {}
    enabled = bool(cloud.get("enabled", False)) and cloud_simulations_platform_enabled()
    return {
        "enabled": enabled,
        "org_flag": bool(cloud.get("enabled", False)),
        "platform_enabled": cloud_simulations_platform_enabled(),
        "credits_per_text_run": int(
            cloud.get("credits_per_text_run")
            or getattr(settings, "CLOUD_SIM_CREDITS_PER_TEXT", DEFAULT_CREDITS_PER_TEXT)
        ),
        "credits_per_audio_run": int(
            cloud.get("credits_per_audio_run")
            or getattr(
                settings, "CLOUD_SIM_CREDITS_PER_AUDIO", DEFAULT_CREDITS_PER_AUDIO
            )
        ),
    }


async def get_or_create_wallet(*, organisation: Organisation) -> OrgCreditWallet:
    wallet, _ = await OrgCreditWallet.objects.aget_or_create(organisation=organisation)
    return wallet


async def credits_snapshot(*, organisation: Organisation) -> dict:
    from apps.telephony.services.capabilities import whatsapp_voice_settings_for

    wallet = await get_or_create_wallet(organisation=organisation)
    return {
        "balance": wallet.balance,
        "cloud_simulations": cloud_settings_for(organisation),
        "whatsapp_voice": whatsapp_voice_settings_for(organisation),
        "message": (
            "Cloud graded simulations and WhatsApp voice use credits. "
            "Interactive Kora test calls and chat tests are included at no credit cost."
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


@atomic_core
def hold_credits(
    *,
    organisation: Organisation,
    amount: int,
    idempotency_key: str,
    ref_type: str,
    ref_id: str,
    metadata: dict | None = None,
    reason: str = CreditLedgerEntry.Reason.CLOUD_SIM_HOLD,
    insufficient_message: str = (
        "Insufficient credits. Top up or use included Kora tests."
    ),
) -> CreditLedgerEntry:
    """Debit credits as a hold. Idempotent on organisation + key."""

    if amount <= 0:
        raise ValidationError("Hold amount must be positive.")

    wallet = _locked_wallet(organisation)
    existing = _entry_for_key(organisation, idempotency_key)
    if existing is not None:
        return existing
    if wallet.balance < amount:
        raise InsufficientCreditsError(
            insufficient_message,
            balance=wallet.balance,
            required=amount,
        )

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
def settle_hold(
    *,
    organisation: Organisation,
    hold: CreditLedgerEntry,
    idempotency_key: str,
    reason: str = CreditLedgerEntry.Reason.CLOUD_SIM_SETTLE,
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
    reason: str = CreditLedgerEntry.Reason.CLOUD_SIM_RELEASE,
) -> CreditLedgerEntry:
    """Refund a hold back to the wallet."""

    wallet = _locked_wallet(organisation)
    existing = _entry_for_key(organisation, idempotency_key)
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


def price_for_mode(*, organisation: Organisation, mode: str) -> int:
    cloud = cloud_settings_for(organisation)
    if mode == "audio":
        return cloud["credits_per_audio_run"]
    return cloud["credits_per_text_run"]


REASON_LABELS = {
    CreditLedgerEntry.Reason.TOP_UP: "Top up",
    CreditLedgerEntry.Reason.GRANT: "Grant",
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
