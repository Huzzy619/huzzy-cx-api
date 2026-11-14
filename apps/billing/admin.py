from django.contrib import admin
from unfold.decorators import display

from apps.billing.models import (
    BillingCustomerLink,
    BillingPaymentIntent,
    CreditLedgerEntry,
    OrgCreditWallet,
    PaymentMethodRef,
    UsageEmissionAudit,
)
from apps.common.admin_base import (
    CREATED_FILTER,
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    ReadOnlyAdminMixin,
    dropdown,
    number_range,
    status_badge,
)


@admin.register(OrgCreditWallet)
class OrgCreditWalletAdmin(BaseAdmin):
    list_display = ("organisation", "balance_display", "updated_at")
    list_filter = (number_range("balance"),)
    list_select_related = ("organisation",)
    search_fields = ("organisation__slug", "organisation__name")
    autocomplete_fields = ("organisation",)
    readonly_fields = TIMESTAMPS

    @display(description="Balance", ordering="balance")
    def balance_display(self, obj):
        return f"{obj.balance:,}"


@admin.register(CreditLedgerEntry)
class CreditLedgerEntryAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "organisation",
        "delta_label",
        "balance_after",
        "reason_label",
        "ref_type",
        "created_at",
    )
    list_filter = (
        dropdown("reason"),
        ORG_FILTER,
        number_range("delta"),
        CREATED_FILTER,
    )
    list_select_related = ("organisation",)
    search_fields = ("organisation__slug", "idempotency_key", "ref_id")
    readonly_fields = TIMESTAMPS

    reason_label = status_badge(
        "reason",
        labels={
            "top_up": "success",
            "grant": "success",
            "cloud_sim_hold": "warning",
            "whatsapp_voice_hold": "warning",
            "cloud_sim_release": "info",
            "whatsapp_voice_release": "info",
        },
    )

    @display(
        description="Delta",
        ordering="delta",
        label={"credit": "success", "debit": "danger"},
    )
    def delta_label(self, obj):
        return ("credit" if obj.delta >= 0 else "debit", f"{obj.delta:+,}")


@admin.register(BillingCustomerLink)
class BillingCustomerLinkAdmin(BaseAdmin):
    list_display = (
        "organisation",
        "external_customer_id",
        "lago_wallet_id",
        "plan_code",
        "currency",
        "wallet_linked",
    )
    list_filter = ("currency", "plan_code")
    list_select_related = ("organisation",)
    search_fields = (
        "organisation__slug",
        "external_customer_id",
        "lago_customer_id",
        "lago_wallet_id",
    )
    autocomplete_fields = ("organisation",)
    readonly_fields = TIMESTAMPS

    @display(description="Wallet linked", boolean=True)
    def wallet_linked(self, obj):
        return bool(obj.lago_wallet_id)


@admin.register(BillingPaymentIntent)
class BillingPaymentIntentAdmin(BaseAdmin):
    list_display = (
        "reference",
        "organisation",
        "gateway_label",
        "purpose",
        "status_label",
        "amount_display",
        "created_at",
    )
    list_filter = (
        dropdown("status"),
        dropdown("gateway"),
        dropdown("purpose"),
        ORG_FILTER,
        number_range("amount_cents"),
        CREATED_FILTER,
    )
    list_select_related = ("organisation",)
    search_fields = ("reference", "lago_invoice_id", "organisation__slug")
    autocomplete_fields = ("organisation",)
    readonly_fields = (*TIMESTAMPS, "provider_payload")
    fieldsets = (
        (
            "Payment",
            {
                "classes": ["tab"],
                "fields": (
                    "organisation",
                    "reference",
                    "gateway",
                    "purpose",
                    "status",
                    "amount_cents",
                    "currency",
                    "lago_invoice_id",
                    "authorization_url",
                ),
            },
        ),
        (
            "Gateway payload",
            {"classes": ["tab"], "fields": ("provider_payload", "idempotency_key")},
        ),
        ("System", {"classes": ["tab"], "fields": TIMESTAMPS}),
    )

    status_label = status_badge("status")
    gateway_label = status_badge(
        "gateway", labels={"paystack": "info", "stripe": "primary"}
    )

    @display(description="Amount", ordering="amount_cents")
    def amount_display(self, obj):
        return f"{obj.amount_cents / 100:,.2f} {obj.currency}"


@admin.register(UsageEmissionAudit)
class UsageEmissionAuditAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "organisation",
        "metric_code",
        "status_label",
        "idempotency_key",
        "lago_accepted_at",
        "created_at",
    )
    list_filter = (dropdown("status"), "metric_code", ORG_FILTER, CREATED_FILTER)
    list_select_related = ("organisation",)
    search_fields = ("organisation__slug", "idempotency_key")
    readonly_fields = TIMESTAMPS

    status_label = status_badge("status")


@admin.register(PaymentMethodRef)
class PaymentMethodRefAdmin(BaseAdmin):
    list_display = ("organisation", "gateway_label", "external_id", "is_default")
    list_filter = (dropdown("gateway"), "is_default")
    list_select_related = ("organisation",)
    search_fields = ("organisation__slug", "external_id")
    autocomplete_fields = ("organisation",)
    readonly_fields = TIMESTAMPS

    gateway_label = status_badge(
        "gateway", labels={"paystack": "info", "stripe": "primary"}
    )
