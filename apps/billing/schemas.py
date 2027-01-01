"""Request and response shapes for the billing endpoints."""

from typing import Any

from ninja import Schema
from pydantic import AliasChoices, Field


def _internal(public: str, internal: str, default: Any = ...):
    """A field sent as ``public`` but filled from the billing code's ``internal`` key.

    Responses never name the billing or payment provider.
    """

    return Field(default, validation_alias=AliasChoices(public, internal))


class WhatsAppVoicePricing(Schema):
    enabled: bool
    org_flag: bool = False
    platform_enabled: bool = False
    credits_per_call: int = 40


class AiMessagingUsage(Schema):
    """AI messaging credits used this month, and how many the plan includes."""

    used: int
    included: int


class CreditsRead(Schema):
    balance: int
    ai_messaging: AiMessagingUsage | None = None
    whatsapp_voice: WhatsAppVoicePricing | None = None
    message: str
    payments_configured: bool = _internal(
        "payments_configured", "lago_configured", False
    )
    billing_linked: bool = _internal("billing_linked", "lago_linked", False)
    pending_top_up: bool = _internal("pending_top_up", "pending_lago_top_up", False)
    checkout_url: str | None = None
    payment_reference: str | None = None
    top_up_credits: int | None = None
    top_up_amount_cents: int | None = None
    top_up_currency: str | None = None


class BillingPaymentStatusRead(Schema):
    reference: str
    status: str
    amount_cents: int
    currency: str
    purpose: str
    top_up_credits: int | None = None


class CreditsTopUpInput(Schema):
    amount: int = Field(ge=1, le=1_000_000)
    idempotency_key: str = Field(min_length=1, max_length=255)


class CreditLedgerEntryRead(Schema):
    id: str
    delta: int
    balance_after: int
    reason: str
    reason_label: str
    direction: str
    ref_type: str
    ref_id: str
    created_at: str
    metadata: dict = Field(default_factory=dict)

    @staticmethod
    def resolve_id(obj) -> str:
        return str(obj.id)

    @staticmethod
    def resolve_reason_label(obj) -> str:
        from apps.billing.services.wallet.credits import REASON_LABELS

        return REASON_LABELS.get(obj.reason, str(obj.reason).replace("_", " ").title())

    @staticmethod
    def resolve_direction(obj) -> str:
        from apps.billing.services.wallet.credits import ledger_entry_direction

        return ledger_entry_direction(obj.delta)

    @staticmethod
    def resolve_created_at(obj) -> str:
        return obj.created_at.isoformat()

    @staticmethod
    def resolve_metadata(obj) -> dict:
        return obj.metadata or {}

    @staticmethod
    def resolve_ref_type(obj) -> str:
        return obj.ref_type or ""

    @staticmethod
    def resolve_ref_id(obj) -> str:
        return obj.ref_id or ""


class BillingStatusRead(Schema):
    payments_configured: bool = _internal("payments_configured", "lago_configured")
    billing_linked: bool = _internal("billing_linked", "lago_linked")
    external_customer_id: str | None = None
    currency: str
    balance: int


class BillingPlanRead(Schema):
    code: str
    tier: str
    name: str
    interval: str
    interval_months: int
    currency: str
    workspace_amount_cents: int
    workspace_monthly_amount_cents: int
    seat_amount_cents: int
    seat_billed_monthly: bool
    max_seats: int | None
    rank: int
    features: list[str]
    entitlements: dict[str, bool | int]


class PendingPlanChangeRead(Schema):
    plan_code: str
    plan_name: str
    effective_at: str | None = None
    status: str


class BillingSubscriptionRead(Schema):
    organisation_id: str
    plan_code: str
    plan_name: str
    tier: str
    interval: str
    status: str
    currency: str
    current_period_ends_at: str | None = None
    seat_count: int
    max_seats: int | None
    entitlements: dict[str, bool | int]
    features: list[str]
    cancel_at_period_end: bool
    pending_change: PendingPlanChangeRead | None = None
    checkout_url: str | None = None
    payment_reference: str | None = None


class ChangeBillingPlanInput(Schema):
    plan_code: str = Field(min_length=1, max_length=80)
    idempotency_key: str = Field(min_length=1, max_length=255)


# --- Phone billing (M11) --------------------------------------------------------------


class ChannelUsageRead(Schema):
    channel: str
    conversations: int


class BillingSummaryRead(Schema):
    """Balance and this month's usage, for the phone's Billing screen."""

    balance: int
    low_balance: bool
    low_balance_threshold: int
    period_start: str
    usage: list[ChannelUsageRead] = []


class InvoiceRead(Schema):
    id: str
    number: str
    issued_on: str | None = None
    amount_cents: int
    currency: str
    # pending | succeeded | failed (Lago payment status).
    payment_status: str
    # Lago's signed PDF link; empty until Lago has rendered it.
    file_url: str = ""


class InvoicesRead(Schema):
    # False when no billing provider is linked: the list is empty for that reason.
    available: bool
    items: list[InvoiceRead] = []
