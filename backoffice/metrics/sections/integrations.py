"""Integration and webhook figures for the backoffice dashboard."""

from django.db.models import Avg, Count, Q
from django.urls import reverse

from apps.developer.models import APIKey, WebhookHealth, WebhookSendAudit
from apps.integrations.models import IntegrationSource, ToolDefinition, ToolInvocation

from ..helpers import (
    breakdown,
    daily_counts,
    kpi,
    percent,
    series_chart,
    start_of_window,
    table,
)

_FAILED = [
    ToolInvocation.Status.FAILED,
    ToolInvocation.Status.TIMEOUT,
    ToolInvocation.Status.BLOCKED_SECURITY,
]


def build(days: int) -> dict:
    """Connected sources, tool failures and speed, and webhook sends."""

    start = start_of_window(days)
    sources = IntegrationSource.objects.all()
    invocations = ToolInvocation.objects.filter(created_at__gte=start)
    inv_total = invocations.count()
    inv_failed = invocations.filter(status__in=_FAILED).count()
    avg_latency = invocations.aggregate(v=Avg("latency_ms"))["v"]
    sends = WebhookSendAudit.objects.filter(created_at__gte=start)
    send_failed = sends.filter(status=WebhookSendAudit.Status.FAILED).count()
    connected = sources.filter(status=IntegrationSource.Status.CONNECTED).count()
    errored = sources.filter(status=IntegrationSource.Status.ERROR).count()
    live_keys = APIKey.objects.filter(
        environment=APIKey.Environment.LIVE, is_active=True
    ).count()

    kpis = [
        kpi(
            "Connected sources",
            f"{connected}/{sources.count()}",
            icon="hub",
            footer=f"{errored} in error",
            href=reverse("dcr_integrations_ops:index"),
        ),
        kpi(
            "Enabled tools",
            ToolDefinition.objects.filter(status=ToolDefinition.Status.ENABLED).count(),
            icon="handyman",
            footer=(
                f"{ToolDefinition.objects.filter(status=ToolDefinition.Status.PROPOSED).count()}"
                " awaiting review"
            ),
            href=reverse("admin:integrations_tooldefinition_changelist"),
        ),
        kpi(
            "Tool invocations",
            inv_total,
            icon="bolt",
            footer=f"{int(avg_latency or 0)} ms average latency",
            href=reverse("admin:integrations_toolinvocation_changelist"),
        ),
        kpi(
            "Invocation error rate",
            percent(inv_failed, inv_total),
            icon="error",
            footer=f"{inv_failed} failed, timed out or blocked",
            variant="danger" if inv_failed else "",
        ),
        kpi(
            "Active API keys",
            APIKey.objects.filter(is_active=True, revoked_at__isnull=True).count(),
            icon="vpn_key",
            footer=f"{live_keys} live",
            href=reverse("admin:developer_apikey_changelist"),
        ),
        kpi(
            "Webhook send failures",
            send_failed,
            icon="outgoing_mail",
            footer=f"{percent(send_failed, sends.count())} of {sends.count()} sends",
            href=reverse("admin:developer_webhooksendaudit_changelist")
            + "?status__exact=failed",
            variant="warning" if send_failed else "",
        ),
    ]

    failing_tools = list(
        invocations.values("tool_name", "organisation__slug")
        .annotate(
            n=Count("pk"),
            failed=Count("pk", filter=Q(status__in=_FAILED)),
            latency=Avg("latency_ms"),
        )
        .filter(failed__gt=0)
        .order_by("-failed")[:10]
    )

    panels = [
        {
            "kind": "line",
            "title": "Tool invocations per day",
            "subtitle": "By status",
            "chart": series_chart(
                daily_counts(
                    ToolInvocation.objects.all(), "created_at", days, split_by="status"
                ),
                days,
            ),
            "wide": True,
        },
        {
            "kind": "breakdown",
            "title": "Integration source status",
            "items": breakdown(sources, "status"),
        },
        {
            "kind": "breakdown",
            "title": "Webhook endpoint health",
            "items": breakdown(WebhookHealth.objects.all(), "status"),
        },
        {
            "kind": "table",
            "title": "Failing tools",
            "table": table(
                ["Tool", "Organisation", "Calls", "Failures", "Avg latency"],
                [
                    [
                        row["tool_name"],
                        row["organisation__slug"],
                        row["n"],
                        row["failed"],
                        f"{int(row['latency'] or 0)} ms",
                    ]
                    for row in failing_tools
                ],
            ),
            "wide": True,
        },
    ]

    return {"kpis": kpis, "panels": panels}
