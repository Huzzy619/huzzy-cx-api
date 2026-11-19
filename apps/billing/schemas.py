from ninja import Schema
from pydantic import Field


class CloudSimPricing(Schema):
    enabled: bool
    org_flag: bool = False
    platform_enabled: bool = False
    credits_per_text_run: int
    credits_per_audio_run: int


class WhatsAppVoicePricing(Schema):
    enabled: bool
    org_flag: bool = False
    platform_enabled: bool = False
    credits_per_call: int = 40


class CreditsRead(Schema):
    balance: int
    cloud_simulations: CloudSimPricing
    whatsapp_voice: WhatsAppVoicePricing | None = None
    message: str
    lago_configured: bool = False
    lago_linked: bool = False
    pending_lago_top_up: bool = False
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
        from apps.billing.services.credits import REASON_LABELS

        return REASON_LABELS.get(obj.reason, str(obj.reason).replace("_", " ").title())

    @staticmethod
    def resolve_direction(obj) -> str:
        from apps.billing.services.credits import ledger_entry_direction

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
    lago_configured: bool
    lago_linked: bool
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
