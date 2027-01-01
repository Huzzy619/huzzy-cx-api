"""Conversation and routing figures for the backoffice dashboard."""

from django.db.models import Avg, Count, F, Q
from django.urls import reverse

from apps.interactions.models import Interaction
from apps.routing.models import RoutingAttempt

from ..helpers import (
    breakdown,
    daily_counts,
    doughnut_chart,
    kpi,
    percent,
    series_chart,
    start_of_window,
    table,
)


def _duration(seconds: float | None) -> str:
    if not seconds:
        return "—"

    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}m {secs:02d}s"


def build(days: int) -> dict:
    """Conversation volume, answer and abandon rates, routing and queues."""

    start = start_of_window(days)
    interactions = Interaction.objects.filter(created_at__gte=start)
    total = interactions.count()
    answered = interactions.filter(answered_at__isnull=False).count()
    abandoned = interactions.filter(status=Interaction.Status.ABANDONED).count()
    failed = interactions.filter(status=Interaction.Status.FAILED).count()
    aht = interactions.filter(
        answered_at__isnull=False, ended_at__isnull=False
    ).aggregate(value=Avg(F("ended_at") - F("answered_at")))["value"]
    enrichment_failed = interactions.filter(
        ai_enrichment_status=Interaction.AIEnrichmentStatus.FAILED
    ).count()

    routing = RoutingAttempt.objects.filter(created_at__gte=start)
    routing_total = routing.count()
    routing_connected = routing.filter(outcome=RoutingAttempt.Outcome.CONNECTED).count()
    routing_latency = routing.aggregate(value=Avg("evaluation_latency_ms"))["value"]

    changelist = reverse("admin:interactions_interaction_changelist")
    kpis = [
        kpi(
            "Interactions",
            total,
            icon="forum",
            footer=f"Last {days} days",
            href=changelist,
        ),
        kpi(
            "Answer rate",
            percent(answered, total),
            icon="call_received",
            footer=f"{answered} answered",
        ),
        kpi(
            "Abandoned",
            abandoned,
            icon="call_missed",
            footer=f"{percent(abandoned, total)} of interactions",
            href=f"{changelist}?status__exact=abandoned",
            variant="warning" if abandoned else "",
        ),
        kpi(
            "Avg handle time",
            _duration(aht.total_seconds() if aht else None),
            icon="timer",
            footer="Answered → ended",
        ),
        kpi(
            "Routing connect rate",
            percent(routing_connected, routing_total),
            icon="alt_route",
            footer=(
                f"{routing_total} attempts · "
                f"{int(routing_latency or 0)} ms avg evaluation"
            ),
            href=reverse("admin:routing_routingattempt_changelist"),
        ),
        kpi(
            "AI enrichment failures",
            enrichment_failed,
            icon="auto_awesome",
            footer=f"{failed} interactions failed overall",
            href=f"{changelist}?ai_enrichment_status__exact=failed",
            variant="danger" if enrichment_failed else "",
        ),
    ]

    channel_items = breakdown(interactions, "channel")

    queues = list(
        interactions.exclude(queue__isnull=True)
        .values("queue__name", "organisation__slug")
        .annotate(
            n=Count("pk"),
            abandoned=Count("pk", filter=Q(status=Interaction.Status.ABANDONED)),
            answered=Count("pk", filter=Q(answered_at__isnull=False)),
        )
        .order_by("-n")[:10]
    )

    panels = [
        {
            "kind": "line",
            "title": "Interactions per day",
            "subtitle": "Inbound vs outbound",
            "chart": series_chart(
                daily_counts(
                    Interaction.objects.all(), "created_at", days, split_by="direction"
                ),
                days,
            ),
            "wide": True,
        },
        {
            "kind": "doughnut",
            "title": "Channel mix",
            "chart": doughnut_chart(channel_items),
            "items": channel_items,
        },
        {
            "kind": "breakdown",
            "title": "Routing outcomes",
            "items": breakdown(routing, "outcome"),
        },
        {
            "kind": "breakdown",
            "title": "Interaction status",
            "items": breakdown(interactions, "status", limit=12),
        },
        {
            "kind": "breakdown",
            "title": "AI enrichment",
            "items": breakdown(interactions, "ai_enrichment_status"),
        },
        {
            "kind": "table",
            "title": "Busiest queues",
            "table": table(
                ["Queue", "Organisation", "Interactions", "Answered", "Abandoned"],
                [
                    [
                        row["queue__name"],
                        row["organisation__slug"],
                        row["n"],
                        percent(row["answered"], row["n"]),
                        row["abandoned"],
                    ]
                    for row in queues
                ],
            ),
            "wide": True,
        },
    ]

    return {"kpis": kpis, "panels": panels}
