"""Integrations ops query helpers."""

from asgiref.sync import async_to_sync
from django.db.models import Q, QuerySet

from apps.integrations.models import IntegrationSource, ToolInvocation
from apps.organisations.models import Organisation
from backoffice.control_room.org_lookup import resolve_org as resolve_org


def integrations_metrics(*, org: Organisation | None = None) -> dict[str, int]:
    sources = IntegrationSource.objects.all()
    invocations = ToolInvocation.objects.all()

    if org is not None:
        sources = sources.filter(organisation=org)
        invocations = invocations.filter(organisation=org)

    return {
        "error_sources": sources.filter(status=IntegrationSource.Status.ERROR).count(),
        "connected_sources": sources.filter(
            status=IntegrationSource.Status.CONNECTED
        ).count(),
        "failed_invocations": invocations.filter(
            status__in=[
                ToolInvocation.Status.FAILED,
                ToolInvocation.Status.TIMEOUT,
                ToolInvocation.Status.BLOCKED_SECURITY,
            ]
        ).count(),
    }


def error_sources(
    *, org: Organisation | None = None, limit: int = 50
) -> QuerySet[IntegrationSource]:
    qs = IntegrationSource.objects.select_related("organisation").filter(
        status=IntegrationSource.Status.ERROR
    )

    if org is not None:
        qs = qs.filter(organisation=org)

    return qs.order_by("-updated_at")[:limit]


def search_sources(
    query: str = "", *, org: Organisation | None = None, limit: int = 50
) -> QuerySet[IntegrationSource]:
    qs = IntegrationSource.objects.select_related("organisation").order_by(
        "-updated_at"
    )

    if org is not None:
        qs = qs.filter(organisation=org)

    query = (query or "").strip()
    if query:
        qs = qs.filter(
            Q(name__icontains=query) | Q(organisation__slug__icontains=query)
        )

    return qs[:limit]


def recent_failed_invocations(
    *, org: Organisation | None = None, limit: int = 50
) -> QuerySet[ToolInvocation]:
    qs = ToolInvocation.objects.select_related("organisation", "tool").filter(
        status__in=[
            ToolInvocation.Status.FAILED,
            ToolInvocation.Status.TIMEOUT,
            ToolInvocation.Status.BLOCKED_SECURITY,
        ]
    )

    if org is not None:
        qs = qs.filter(organisation=org)

    return qs.order_by("-created_at")[:limit]


def rediscover(source: IntegrationSource) -> int:
    from apps.integrations.services.sources.connect import rediscover_source

    tools = async_to_sync(rediscover_source)(
        organisation_id=source.organisation_id, source_id=source.id
    )
    return len(tools)
