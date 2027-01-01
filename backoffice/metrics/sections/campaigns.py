"""Campaign and callback figures for the backoffice dashboard."""

from django.db.models import Count, Q
from django.urls import reverse

from apps.campaigns.models import (
    CallbackRequest,
    DialAttempt,
    OutboundCampaign,
    SuppressionEntry,
)

from ..helpers import (
    breakdown,
    daily_counts,
    doughnut_chart,
    kpi,
    label_cell,
    percent,
    series_chart,
    start_of_window,
    table,
)

_CONNECTED = [DialAttempt.Status.CONNECTED, DialAttempt.Status.COMPLETED]


def build(days: int) -> dict:
    """Dial results, open callbacks and the busiest campaigns."""

    start = start_of_window(days)
    dials = DialAttempt.objects.filter(created_at__gte=start)
    dial_total = dials.count()
    dial_connected = dials.filter(status__in=_CONNECTED).count()
    dial_failed = dials.filter(status=DialAttempt.Status.FAILED).count()

    open_callbacks = CallbackRequest.objects.filter(
        status__in=[
            CallbackRequest.Status.REQUESTED,
            CallbackRequest.Status.SCHEDULED,
            CallbackRequest.Status.DIALING,
        ]
    ).count()

    campaigns_url = reverse("admin:campaigns_outboundcampaign_changelist")
    kpis = [
        kpi(
            "Running campaigns",
            OutboundCampaign.objects.filter(
                status=OutboundCampaign.Status.RUNNING
            ).count(),
            icon="campaign",
            footer=(
                f"{OutboundCampaign.objects.filter(status=OutboundCampaign.Status.SCHEDULED).count()}"
                " scheduled"
            ),
            href=f"{campaigns_url}?status__exact=running",
        ),
        kpi(
            "Dial attempts",
            dial_total,
            icon="phone_forwarded",
            footer=f"Last {days} days",
            href=reverse("admin:campaigns_dialattempt_changelist"),
        ),
        kpi(
            "Connect rate",
            percent(dial_connected, dial_total),
            icon="call",
            footer=f"{dial_connected} connected",
        ),
        kpi(
            "Failed dials",
            dial_failed,
            icon="call_end",
            footer=percent(dial_failed, dial_total),
            href=reverse("admin:campaigns_dialattempt_changelist")
            + "?status__exact=failed",
            variant="danger" if dial_failed else "",
        ),
        kpi(
            "Open callbacks",
            open_callbacks,
            icon="phone_callback",
            footer="Requested, scheduled or dialing",
            href=reverse("admin:campaigns_callbackrequest_changelist"),
        ),
        kpi(
            "Suppressed numbers",
            SuppressionEntry.objects.filter(is_active=True).count(),
            icon="block",
            footer="Active suppression entries",
            href=reverse("admin:campaigns_suppressionentry_changelist"),
        ),
    ]

    dial_status = breakdown(dials, "status")

    by_campaign = list(
        dials.exclude(campaign__isnull=True)
        .values(
            "campaign_id", "campaign__name", "campaign__status", "organisation__slug"
        )
        .annotate(
            n=Count("pk"),
            connected=Count("pk", filter=Q(status__in=_CONNECTED)),
            failed=Count("pk", filter=Q(status=DialAttempt.Status.FAILED)),
        )
        .order_by("-n")[:10]
    )

    panels = [
        {
            "kind": "line",
            "title": "Dial attempts per day",
            "subtitle": "By outcome",
            "chart": series_chart(
                daily_counts(
                    DialAttempt.objects.all(), "created_at", days, split_by="status"
                ),
                days,
            ),
            "wide": True,
        },
        {
            "kind": "doughnut",
            "title": "Dial outcomes",
            "chart": doughnut_chart(dial_status),
            "items": dial_status,
        },
        {
            "kind": "breakdown",
            "title": "Campaigns by status",
            "items": breakdown(OutboundCampaign.objects.all(), "status"),
        },
        {
            "kind": "breakdown",
            "title": "Callbacks by status",
            "items": breakdown(
                CallbackRequest.objects.filter(created_at__gte=start), "status"
            ),
        },
        {
            "kind": "table",
            "title": "Campaign performance",
            "table": table(
                [
                    "Campaign",
                    "Organisation",
                    "Status",
                    "Dials",
                    "Connect rate",
                    "Failed",
                ],
                [
                    [
                        row["campaign__name"],
                        row["organisation__slug"],
                        label_cell(row["campaign__status"]),
                        row["n"],
                        percent(row["connected"], row["n"]),
                        row["failed"],
                    ]
                    for row in by_campaign
                ],
                links=[
                    reverse(
                        "admin:campaigns_outboundcampaign_change",
                        args=[row["campaign_id"]],
                    )
                    for row in by_campaign
                ],
            ),
            "wide": True,
        },
    ]

    return {"kpis": kpis, "panels": panels}
