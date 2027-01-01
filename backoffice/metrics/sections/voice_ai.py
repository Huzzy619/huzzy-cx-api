"""Voice agent figures for the backoffice dashboard."""

from django.db.models import Count, Q
from django.urls import reverse

from apps.activation.services.starts import new_agents, starts_since, template_usage
from apps.voice_agents.models import (
    CloudSimulationRun,
    IdentityVerificationAttempt,
    VoiceAgent,
    VoiceAgentVersion,
    VoiceSession,
    VoiceToolInvocation,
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


def build(days: int) -> dict:
    """Voice sessions, tools, identity checks and how new agents were started."""

    start = start_of_window(days)
    sessions = VoiceSession.objects.filter(created_at__gte=start)
    session_total = sessions.count()
    session_failed = sessions.filter(status=VoiceSession.Status.FAILED).count()

    tools = VoiceToolInvocation.objects.filter(created_at__gte=start)
    tool_total = tools.count()

    tool_failed = tools.filter(
        status__in=[
            VoiceToolInvocation.Status.FAILED,
            VoiceToolInvocation.Status.DENIED,
        ]
    ).count()

    idv = IdentityVerificationAttempt.objects.filter(created_at__gte=start)
    idv_total = idv.count()
    idv_verified = idv.filter(
        status=IdentityVerificationAttempt.Status.VERIFIED
    ).count()

    sims = CloudSimulationRun.objects.filter(created_at__gte=start)
    failed_sims = sims.filter(status=CloudSimulationRun.Status.FAILED).count()

    kpis = [
        kpi(
            "Voice sessions",
            session_total,
            icon="graphic_eq",
            footer=f"Last {days} days",
            href=reverse("admin:voice_agents_voicesession_changelist"),
        ),
        kpi(
            "Session failure rate",
            percent(session_failed, session_total),
            icon="error",
            footer=f"{session_failed} failed",
            href=reverse("admin:voice_agents_voicesession_changelist")
            + "?status__exact=failed",
            variant="danger" if session_failed else "",
        ),
        kpi(
            "Tool calls",
            tool_total,
            icon="build",
            footer=f"{percent(tool_failed, tool_total)} failed or denied",
            href=reverse("admin:voice_agents_voicetoolinvocation_changelist"),
        ),
        kpi(
            "ID verification pass rate",
            percent(idv_verified, idv_total),
            icon="verified_user",
            footer=f"{idv_total} attempts",
        ),
        kpi(
            "Active voice agents",
            VoiceAgent.objects.filter(status=VoiceAgent.Status.ACTIVE).count(),
            icon="smart_toy",
            footer=(
                f"{VoiceAgentVersion.objects.filter(status=VoiceAgentVersion.Status.PUBLISHED).count()}"
                " published versions"
            ),
            href=reverse("admin:voice_agents_voiceagent_changelist"),
        ),
        kpi(
            "Simulation runs",
            sims.count(),
            icon="science",
            footer=f"{failed_sims} failed",
        ),
    ]

    auth_items = breakdown(sessions, "authentication_status")

    top_tools = list(
        tools.values("tool_name")
        .annotate(
            n=Count("pk"),
            failed=Count(
                "pk",
                filter=Q(
                    status__in=[
                        VoiceToolInvocation.Status.FAILED,
                        VoiceToolInvocation.Status.DENIED,
                    ]
                ),
            ),
        )
        .order_by("-n")[:10]
    )

    agents = list(
        VoiceAgentVersion.objects.values(
            "voice_agent__name",
            "voice_agent__organisation__slug",
            "voice_agent__status",
        )
        .annotate(
            versions=Count("pk"),
            published=Count("pk", filter=Q(status=VoiceAgentVersion.Status.PUBLISHED)),
        )
        .order_by("-versions")[:10]
    )

    starts = starts_since(start)
    start_items = breakdown(new_agents(starts), "method")

    panels = [
        {
            "kind": "line",
            "title": "Voice sessions per day",
            "subtitle": "By final status",
            "chart": series_chart(
                daily_counts(
                    VoiceSession.objects.all(), "created_at", days, split_by="status"
                ),
                days,
            ),
            "wide": True,
        },
        {
            "kind": "doughnut",
            "title": "Caller authentication",
            "chart": doughnut_chart(auth_items),
            "items": auth_items,
        },
        {
            "kind": "doughnut",
            "title": "How agents are created",
            "subtitle": "Blank, from a template or from a description",
            "chart": doughnut_chart(start_items),
            "items": start_items,
        },
        {
            "kind": "breakdown",
            "title": "Where agents are created",
            "items": breakdown(new_agents(starts), "via"),
        },
        {
            "kind": "table",
            "title": "Most used templates",
            "subtitle": "New agents, and existing ones filled in again",
            "table": table(
                ["Template", "Uses", "Organisations"],
                [
                    [row["name"], row["uses"], row["organisations"]]
                    for row in template_usage(starts)[:10]
                ],
            ),
            "wide": True,
        },
        {
            "kind": "breakdown",
            "title": "Session termination",
            "items": breakdown(sessions, "termination_reason"),
        },
        {
            "kind": "table",
            "title": "Most-called voice tools",
            "table": table(
                ["Tool", "Calls", "Failed / denied", "Failure rate"],
                [
                    [
                        row["tool_name"],
                        row["n"],
                        row["failed"],
                        percent(row["failed"], row["n"]),
                    ]
                    for row in top_tools
                ],
            ),
        },
        {
            "kind": "table",
            "title": "Voice agents by version count",
            "table": table(
                ["Agent", "Organisation", "Status", "Versions", "Published"],
                [
                    [
                        row["voice_agent__name"],
                        row["voice_agent__organisation__slug"],
                        label_cell(row["voice_agent__status"]),
                        row["versions"],
                        row["published"],
                    ]
                    for row in agents
                ],
            ),
        },
    ]

    return {"kpis": kpis, "panels": panels}
