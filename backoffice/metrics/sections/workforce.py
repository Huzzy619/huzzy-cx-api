"""Member, team and agent figures for the backoffice dashboard."""

from django.db.models import Count, Q
from django.urls import reverse

from apps.identity.models import OrganisationMembership, User
from apps.workforce.models import AgentActivity, AgentProfile

from ..helpers import breakdown, doughnut_chart, kpi, percent, table


def build(days: int) -> dict:
    """Members by role, MFA use, agent states and teams."""

    memberships = OrganisationMembership.objects.all()
    active_members = memberships.filter(status=OrganisationMembership.Status.ACTIVE)
    users = User.objects.filter(is_active=True)
    user_total = users.count()
    mfa_users = users.filter(mfa_enabled=True).count()
    open_activity = AgentActivity.objects.filter(ended_at__isnull=True)

    memberships_url = reverse("admin:identity_organisationmembership_changelist")
    kpis = [
        kpi(
            "Active memberships",
            active_members.count(),
            icon="badge",
            footer=f"{memberships.count()} total",
            href=f"{memberships_url}?status__exact=active",
        ),
        kpi(
            "Pending invitations",
            memberships.filter(status=OrganisationMembership.Status.INVITED).count(),
            icon="mail",
            footer="Invited, not yet joined",
            href=f"{memberships_url}?status__exact=invited",
        ),
        kpi(
            "Agent profiles",
            AgentProfile.objects.filter(status=AgentProfile.Status.ACTIVE).count(),
            icon="support_agent",
            footer=f"{AgentProfile.objects.count()} total",
            href=reverse("admin:workforce_agentprofile_changelist"),
        ),
        kpi(
            "Agents online",
            open_activity.exclude(state=AgentActivity.State.OFFLINE)
            .values("agent_id")
            .distinct()
            .count(),
            icon="radio_button_checked",
            footer="Open activity, not offline",
            href=reverse("admin:workforce_agentactivity_changelist"),
        ),
        kpi(
            "MFA adoption",
            percent(mfa_users, user_total),
            icon="shield_lock",
            footer=f"{mfa_users} of {user_total} active users",
            variant="warning" if user_total and mfa_users / user_total < 0.5 else "",
        ),
        kpi(
            "Staff users",
            users.filter(is_staff=True).count(),
            icon="admin_panel_settings",
            footer=f"{users.filter(is_superuser=True).count()} superusers",
            href=reverse("admin:identity_user_changelist") + "?is_staff__exact=1",
        ),
    ]

    role_items = breakdown(active_members, "role")

    teams = list(
        AgentProfile.objects.exclude(team__isnull=True)
        .values("team__name", "organisation__slug")
        .annotate(
            n=Count("pk"),
            active=Count("pk", filter=Q(status=AgentProfile.Status.ACTIVE)),
        )
        .order_by("-n")[:10]
    )

    panels = [
        {
            "kind": "doughnut",
            "title": "Active members by role",
            "chart": doughnut_chart(role_items),
            "items": role_items,
        },
        {
            "kind": "breakdown",
            "title": "Current agent state",
            "items": breakdown(open_activity, "state"),
        },
        {
            "kind": "breakdown",
            "title": "Membership status",
            "items": breakdown(memberships, "status"),
        },
        {
            "kind": "breakdown",
            "title": "Preferred agent delivery",
            "items": breakdown(AgentProfile.objects.all(), "preferred_delivery"),
        },
        {
            "kind": "table",
            "title": "Teams",
            "table": table(
                ["Team", "Organisation", "Agents", "Active"],
                [
                    [
                        row["team__name"],
                        row["organisation__slug"],
                        row["n"],
                        row["active"],
                    ]
                    for row in teams
                ],
            ),
            "wide": True,
        },
    ]

    return {"kpis": kpis, "panels": panels}
