"""Credit wallet (S15) + Lago commercial link / usage audit (S13).

Dual ledger: Lago rates and invoices; OrgCreditWallet is request-path for Cloud sims.
"""

from typing import TYPE_CHECKING
from uuid import UUID

from django.db import models

from apps.common.models import BaseModel
from apps.organisations.models import Organisation


class OrgCreditWallet(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID

    organisation = models.OneToOneField(
        Organisation,
        on_delete=models.CASCADE,
        related_name="credit_wallet",
    )
    balance = models.PositiveIntegerField(default=0)

    def __str__(self) -> str:
        return f"{self.organisation_id}:{self.balance}"


class CreditLedgerEntry(BaseModel):
    class Reason(models.TextChoices):
        CLOUD_SIM_HOLD = "cloud_sim_hold", "Cloud sim hold"
        CLOUD_SIM_SETTLE = "cloud_sim_settle", "Cloud sim settle"
        CLOUD_SIM_RELEASE = "cloud_sim_release", "Cloud sim release"
        WHATSAPP_VOICE_HOLD = "whatsapp_voice_hold", "WhatsApp voice hold"
        WHATSAPP_VOICE_SETTLE = "whatsapp_voice_settle", "WhatsApp voice settle"
        WHATSAPP_VOICE_RELEASE = "whatsapp_voice_release", "WhatsApp voice release"
        TOP_UP = "top_up", "Top up"
        GRANT = "grant", "Grant"
        AI_MESSAGING = "ai_messaging", "AI messaging"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="credit_ledger_entries",
    )
    delta = models.IntegerField()
    balance_after = models.PositiveIntegerField()
    reason = models.CharField(max_length=40, choices=Reason.choices)
    idempotency_key = models.CharField(max_length=255)
    ref_type = models.CharField(max_length=80, blank=True, default="")
    ref_id = models.CharField(max_length=120, blank=True, default="")
    metadata = models.JSONField(default=dict, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "idempotency_key"],
                name="uniq_credit_ledger_idempotency",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "-created_at"],
                name="credit_ledger_org_created_idx",
            ),
        ]


class BillingCustomerLink(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID

    """Maps a Kora organisation to Lago customer / subscription / wallet."""

    PENDING_CHANGE_FIELDS = (
        "pending_subscription_external_id",
        "pending_plan_code",
        "pending_change_key",
        "pending_effective_at",
        "pending_change_status",
    )

    organisation = models.OneToOneField(
        Organisation,
        on_delete=models.CASCADE,
        related_name="billing_customer_link",
    )
    external_customer_id = models.CharField(max_length=120, unique=True)
    lago_customer_id = models.CharField(max_length=64, blank=True, default="")
    external_subscription_id = models.CharField(max_length=120, unique=True)
    lago_subscription_id = models.CharField(max_length=64, blank=True, default="")
    lago_wallet_id = models.CharField(max_length=64, blank=True, default="")
    wallet_code = models.CharField(max_length=80, default="kora_prepaid")
    plan_code = models.CharField(max_length=80, default="kora_default")
    subscription_status = models.CharField(max_length=32, default="active")
    pending_subscription_external_id = models.CharField(
        max_length=120, blank=True, default=""
    )
    pending_plan_code = models.CharField(max_length=80, blank=True, default="")
    pending_change_key = models.CharField(max_length=255, blank=True, default="")
    pending_effective_at = models.DateTimeField(null=True, blank=True)
    pending_change_status = models.CharField(max_length=20, blank=True, default="")
    cancel_at_period_end = models.BooleanField(default=False)
    currency = models.CharField(max_length=8, default="NGN")
    profile = models.JSONField(
        default=dict,
        blank=True,
        help_text="wallet_threshold, auto_recharge, preferred_currency overrides",
    )

    def __str__(self) -> str:
        return f"{self.organisation_id}:{self.external_customer_id}"

    def clear_pending_change(self) -> None:
        """Forget the plan change in progress. The caller saves."""

        self.pending_subscription_external_id = ""
        self.pending_plan_code = ""
        self.pending_change_key = ""
        self.pending_effective_at = None
        self.pending_change_status = ""


class UsageEmissionAudit(BaseModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"
        SKIPPED = "skipped", "Skipped"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="usage_emission_audits",
    )
    idempotency_key = models.CharField(max_length=255)
    metric_code = models.CharField(max_length=80)
    properties = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    lago_accepted_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default="")

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "idempotency_key"],
                name="uniq_usage_emission_idempotency",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "-created_at"],
                name="usage_emission_org_created_idx",
            ),
        ]


class PaymentMethodRef(BaseModel):
    class Gateway(models.TextChoices):
        PAYSTACK = "paystack", "Paystack"
        STRIPE = "stripe", "Stripe"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="payment_method_refs",
    )
    gateway = models.CharField(max_length=20, choices=Gateway.choices)
    external_id = models.CharField(max_length=120)
    is_default = models.BooleanField(default=False)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "gateway", "external_id"],
                name="uniq_payment_method_ref",
            ),
        ]


class BillingPaymentIntent(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID

    """Tracks a PSP checkout for a Lago invoice (Paystack NGN path)."""

    class Gateway(models.TextChoices):
        PAYSTACK = "paystack", "Paystack"
        STRIPE = "stripe", "Stripe"

    class Purpose(models.TextChoices):
        WALLET_TOP_UP = "wallet_top_up", "Wallet top-up"
        INVOICE = "invoice", "Invoice"

    class Status(models.TextChoices):
        CREATED = "created", "Created"
        PENDING = "pending", "Pending"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="billing_payment_intents",
        null=True,
        blank=True,
    )
    gateway = models.CharField(
        max_length=20, choices=Gateway.choices, default=Gateway.PAYSTACK
    )
    purpose = models.CharField(
        max_length=32, choices=Purpose.choices, default=Purpose.INVOICE
    )
    lago_invoice_id = models.CharField(max_length=64, db_index=True)
    reference = models.CharField(max_length=120, unique=True)
    amount_cents = models.PositiveIntegerField(default=0)
    currency = models.CharField(max_length=8, default="NGN")
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.CREATED
    )
    authorization_url = models.URLField(max_length=512, blank=True, default="")
    provider_payload = models.JSONField(default=dict, blank=True)
    idempotency_key = models.CharField(max_length=255, blank=True, default="")

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "-created_at"],
                name="billing_intent_org_created_idx",
            ),
            models.Index(
                fields=["lago_invoice_id", "status"],
                name="billing_intent_inv_status_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.reference}:{self.status}"

    # The keys Kora keeps in ``provider_payload`` are read and written here.

    @staticmethod
    def top_up_payload(*, credits: int, wallet_transaction_id: str) -> dict:
        return {
            "kora_wallet_top_up": {
                "credits": credits,
                "lago_wallet_transaction_id": wallet_transaction_id,
            }
        }

    @property
    def top_up(self) -> dict:
        return (self.provider_payload or {}).get("kora_wallet_top_up") or {}

    @staticmethod
    def subscription_payload(external_ids: list[str]) -> dict:
        return {"lago_subscription_external_ids": external_ids}

    @property
    def subscription_external_ids(self) -> list[str]:
        payload = self.provider_payload or {}
        return payload.get("lago_subscription_external_ids") or []
