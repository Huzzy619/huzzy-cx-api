"""Billing figures for the backoffice dashboard."""

from django.conf import settings
from django.db.models import Count, Sum
from django.urls import reverse

from apps.billing.models import (
    BillingCustomerLink,
    BillingPaymentIntent,
    CreditLedgerEntry,
    OrgCreditWallet,
    UsageEmissionAudit,
)
from apps.organisations.models import Organisation

from ..helpers import (
    breakdown,
    daily_counts,
    doughnut_chart,
    kpi,
    series_chart,
    start_of_window,
    table,
)


def build(days: int) -> dict:
    """Payments, credit use and organisations with little credit or no billing link."""

    start = start_of_window(days)
    intents = BillingPaymentIntent.objects.filter(created_at__gte=start)
    succeeded = intents.filter(status=BillingPaymentIntent.Status.SUCCEEDED)
    collected = succeeded.values("currency").annotate(total=Sum("amount_cents"))
    collected_label = (
        ", ".join(f"{row['total'] / 100:,.2f} {row['currency']}" for row in collected)
        or "0"
    )

    active_orgs = Organisation.objects.filter(status=Organisation.Status.ACTIVE)
    linked = BillingCustomerLink.objects.filter(organisation__in=active_orgs).count()
    missing_links = active_orgs.count() - linked
    low_threshold = settings.BILLING_LOW_BALANCE_THRESHOLD

    intents_url = reverse("admin:billing_billingpaymentintent_changelist")
    kpis = [
        kpi(
            "Collected",
            collected_label,
            icon="payments",
            footer=f"{succeeded.count()} succeeded payments, last {days} days",
            href=f"{intents_url}?status__exact=succeeded",
        ),
        kpi(
            "Pending intents",
            intents.filter(
                status__in=[
                    BillingPaymentIntent.Status.CREATED,
                    BillingPaymentIntent.Status.PENDING,
                ]
            ).count(),
            icon="hourglass_top",
            footer="Created or awaiting gateway",
            href=f"{intents_url}?status__exact=pending",
        ),
        kpi(
            "Failed intents",
            intents.filter(status=BillingPaymentIntent.Status.FAILED).count(),
            icon="credit_card_off",
            footer=f"Last {days} days",
            href=f"{intents_url}?status__exact=failed",
        ),
        kpi(
            "Prepaid credits",
            f"{OrgCreditWallet.objects.aggregate(t=Sum('balance'))['t'] or 0:,}",
            icon="account_balance_wallet",
            footer=(
                f"{OrgCreditWallet.objects.filter(balance__lt=low_threshold).count()}"
                f" wallets below {low_threshold}"
            ),
            href=reverse("admin:billing_orgcreditwallet_changelist"),
        ),
        kpi(
            "Missing Lago links",
            max(missing_links, 0),
            icon="link_off",
            footer=f"{linked} active orgs linked",
            href=reverse("dcr_billing_ops:index"),
            variant="warning" if missing_links > 0 else "",
        ),
        kpi(
            "Rejected usage emissions",
            UsageEmissionAudit.objects.filter(
                created_at__gte=start, status=UsageEmissionAudit.Status.REJECTED
            ).count(),
            icon="query_stats",
            footer=f"Last {days} days",
            href=reverse("admin:billing_usageemissionaudit_changelist")
            + "?status__exact=rejected",
        ),
    ]

    intent_status = breakdown(intents, "status")

    ledger = list(
        CreditLedgerEntry.objects.filter(created_at__gte=start)
        .values("reason")
        .annotate(n=Count("pk"), credits=Sum("delta"))
        .order_by("reason")
    )

    low_wallets = list(
        OrgCreditWallet.objects.select_related("organisation")
        .filter(balance__lt=low_threshold)
        .order_by("balance")[:10]
    )

    panels = [
        {
            "kind": "line",
            "title": "Payment intents per day",
            "subtitle": "By status",
            "chart": series_chart(
                daily_counts(
                    BillingPaymentIntent.objects.all(),
                    "created_at",
                    days,
                    split_by="status",
                ),
                days,
            ),
            "wide": True,
        },
        {
            "kind": "doughnut",
            "title": "Intent status",
            "chart": doughnut_chart(intent_status),
            "items": intent_status,
        },
        {
            "kind": "table",
            "title": "Credit ledger flow",
            "subtitle": f"Last {days} days",
            "table": table(
                ["Reason", "Entries", "Net credits"],
                [
                    [
                        row["reason"].replace("_", " "),
                        row["n"],
                        f"{row['credits'] or 0:+,}",
                    ]
                    for row in ledger
                ],
            ),
        },
        {
            "kind": "table",
            "title": "Low-balance wallets",
            "subtitle": f"Below {low_threshold} credits",
            "table": table(
                ["Organisation", "Balance", "Updated"],
                [
                    [
                        wallet.organisation.slug,
                        f"{wallet.balance:,}",
                        wallet.updated_at.strftime("%Y-%m-%d %H:%M"),
                    ]
                    for wallet in low_wallets
                ],
                links=[
                    reverse("dcr_org_console:detail", args=[wallet.organisation_id])
                    for wallet in low_wallets
                ],
            ),
            "wide": True,
        },
    ]

    return {"kpis": kpis, "panels": panels}
