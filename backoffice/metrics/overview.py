"""Admin index (overview) payload."""

from datetime import timedelta

from django.db.models import Sum
from django.urls import reverse

from apps.activation.services.starts import new_agents, starts_since, template_usage
from apps.billing.models import OrgCreditWallet
from apps.campaigns.models import DialAttempt
from apps.common.models import ProviderLog
from apps.common.outbox import OutboxEvent
from apps.developer.models import WebhookHealth
from apps.integrations.models import IntegrationSource
from apps.interactions.models import Interaction
from apps.organisations.models import Organisation
from apps.telephony.models import SipTrunk
from apps.voice_agents.models import VoiceSession
from apps.workforce.models import AgentActivity

from .helpers import (
    breakdown,
    daily_counts,
    delta_footer,
    doughnut_chart,
    kpi,
    label_cell,
    percent,
    series_chart,
    start_of_today,
    start_of_window,
    table,
)


def build_overview(days: int) -> dict:
    """Figures, charts and health for the backoffice front page."""

    today = start_of_today()
    yesterday = today - timedelta(days=1)
    window_start = start_of_window(days)

    interactions = Interaction.objects.all()
    today_count = interactions.filter(created_at__gte=today).count()
    yesterday_count = interactions.filter(
        created_at__gte=yesterday, created_at__lt=today
    ).count()

    dials_today = DialAttempt.objects.filter(created_at__gte=today)
    dials_today_total = dials_today.count()
    dials_connected = dials_today.filter(
        status__in=[DialAttempt.Status.CONNECTED, DialAttempt.Status.COMPLETED]
    ).count()

    agents_online = (
        AgentActivity.objects.filter(ended_at__isnull=True)
        .exclude(state=AgentActivity.State.OFFLINE)
        .values("agent_id")
        .distinct()
        .count()
    )

    agents_available = (
        AgentActivity.objects.filter(
            ended_at__isnull=True, state=AgentActivity.State.AVAILABLE
        )
        .values("agent_id")
        .distinct()
        .count()
    )

    orgs = Organisation.objects.all()
    active_orgs = orgs.filter(status=Organisation.Status.ACTIVE).count()
    credit_total = OrgCreditWallet.objects.aggregate(total=Sum("balance"))["total"] or 0

    live_sessions = VoiceSession.objects.filter(
        status__in=[VoiceSession.Status.INITIALIZING, VoiceSession.Status.ACTIVE]
    ).count()

    kpis = [
        kpi(
            "Active organisations",
            active_orgs,
            icon="domain",
            footer=f"{orgs.count()} total tenants",
            href=reverse("admin:organisations_organisation_changelist")
            + "?status__exact=active",
        ),
        kpi(
            "Interactions today",
            today_count,
            icon="forum",
            footer=delta_footer(today_count, yesterday_count),
            href=reverse("backoffice-section-interactions"),
        ),
        kpi(
            "Live voice sessions",
            live_sessions,
            icon="graphic_eq",
            footer="Initializing or active right now",
            href=reverse("admin:voice_agents_voicesession_changelist")
            + "?status__exact=active",
        ),
        kpi(
            "Agents online",
            agents_online,
            icon="support_agent",
            footer=f"{agents_available} available",
            href=reverse("backoffice-section-workforce"),
        ),
        kpi(
            "Campaign dials today",
            dials_today_total,
            icon="phone_forwarded",
            footer=f"{percent(dials_connected, dials_today_total)} connected",
            href=reverse("backoffice-section-campaigns"),
        ),
        kpi(
            "Prepaid credits",
            f"{credit_total:,}",
            icon="account_balance_wallet",
            footer="Sum of all org credit wallets",
            href=reverse("backoffice-section-billing"),
        ),
        *agent_start_kpis(days),
    ]

    status_items = breakdown(
        interactions.filter(created_at__gte=window_start), "status"
    )
    session_items = breakdown(
        VoiceSession.objects.filter(created_at__gte=window_start), "status"
    )

    recent = list(
        interactions.select_related("organisation").order_by("-created_at")[:10]
    )
    recent_table = table(
        ["Interaction", "Organisation", "Channel", "Direction", "Status", "Created"],
        [
            [
                str(item.id)[:8],
                item.organisation.slug if item.organisation_id else "—",
                item.channel,
                item.direction,
                label_cell(item.status),
                item.created_at.strftime("%Y-%m-%d %H:%M"),
            ]
            for item in recent
        ],
        links=[
            reverse("dcr_org_console:interaction_detail", args=[item.id])
            for item in recent
        ],
    )

    panels = [
        {
            "kind": "line",
            "title": "Interactions per day",
            "subtitle": f"By channel, last {days} days",
            "chart": series_chart(
                daily_counts(interactions, "created_at", days, split_by="channel"),
                days,
            ),
            "wide": True,
        },
        {
            "kind": "doughnut",
            "title": "Interaction status",
            "subtitle": f"Last {days} days",
            "chart": doughnut_chart(status_items),
            "items": status_items,
        },
        {
            "kind": "doughnut",
            "title": "Voice session outcomes",
            "subtitle": f"Last {days} days",
            "chart": doughnut_chart(session_items),
            "items": session_items,
        },
        {
            "kind": "table",
            "title": "Latest interactions",
            "subtitle": "Opens the investigation view in Org Console",
            "table": recent_table,
            "wide": True,
        },
    ]

    return {"kpis": kpis, "panels": panels, "health": build_health()}


def agent_start_kpis(days: int) -> list[dict]:
    """How many agents were made, how, and from which template."""

    starts = starts_since(start_of_window(days))
    made = new_agents(starts)
    total = made.count()
    ways = breakdown(made, "method")
    templates = template_usage(starts)
    window = f"last {days} days"

    return [
        kpi(
            "Voice agents created",
            total,
            icon="smart_toy",
            footer=(
                f"{made.values('organisation_id').distinct().count()} "
                f"organisations, {window}"
            ),
            href=reverse("backoffice-section-voice-ai"),
        ),
        kpi(
            "Most common start",
            ways[0]["label"] if ways else "—",
            icon="rocket_launch",
            footer=", ".join(f"{way['label']} {way['percent']:.0f}%" for way in ways)
            or f"No new agents, {window}",
            href=reverse("admin:activation_agentstart_changelist"),
        ),
        kpi(
            "Most used template",
            templates[0]["name"] if templates else "—",
            icon="auto_stories",
            footer=f"Used {templates[0]['uses']} times, {window}"
            if templates
            else f"No template used, {window}",
            href=reverse("admin:activation_agenttemplate_changelist"),
        ),
    ]


def build_health() -> list[dict]:
    """Platform problems that need a human; each links to its console."""

    outbox_failed = OutboxEvent.objects.filter(
        status__in=[OutboxEvent.Status.FAILED, OutboxEvent.Status.DEAD]
    ).count()
    outbox_pending = OutboxEvent.objects.filter(
        status=OutboxEvent.Status.PENDING
    ).count()
    unresolved_logs = ProviderLog.objects.filter(resolved=False).count()
    webhooks = WebhookHealth.objects.exclude(
        status=WebhookHealth.Status.HEALTHY
    ).count()
    trunks = SipTrunk.objects.filter(status=SipTrunk.Status.ERROR).count()
    sources = IntegrationSource.objects.filter(
        status=IntegrationSource.Status.ERROR
    ).count()

    def item(title, count, icon, href, *, warn_only=False):
        if not count:
            variant = "success"
        else:
            variant = "warning" if warn_only else "danger"
        return {
            "title": title,
            "count": count,
            "icon": icon,
            "href": href,
            "variant": variant,
        }

    health_url = reverse("dcr_platform_health:index")

    return [
        item("Failed / dead outbox", outbox_failed, "outbox", health_url),
        item(
            "Pending outbox",
            outbox_pending,
            "hourglass_top",
            health_url + "?status=pending",
            warn_only=True,
        ),
        item(
            "Unresolved provider logs",
            unresolved_logs,
            "receipt",
            reverse("dcr_billing_ops:index"),
        ),
        item("Unhealthy webhooks", webhooks, "webhook", health_url, warn_only=True),
        item(
            "SIP trunks in error",
            trunks,
            "settings_phone",
            reverse("dcr_telephony_ops:index"),
        ),
        item(
            "Integration sources in error",
            sources,
            "cable",
            reverse("dcr_integrations_ops:index"),
        ),
    ]
