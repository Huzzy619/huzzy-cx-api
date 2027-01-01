"""Staff pages for customers' connected sources."""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.common.staff_ops_audit import record_staff_ops_action
from apps.integrations.models import IntegrationSource

from . import services
from .conf import panel_config


@panel_config.permission_required("integrations_overview")
def index(request):
    org_query = request.GET.get("org", "").strip()
    search_query = request.GET.get("q", "").strip()
    org = services.resolve_org(org_query) if org_query else None
    context = panel_config.get_context(
        request,
        title="Integrations Ops",
        metrics=services.integrations_metrics(org=org),
        org_query=org_query,
        search_query=search_query,
        filtered_org=org,
        error_sources=list(services.error_sources(org=org)),
        sources=list(services.search_sources(search_query, org=org)),
        failed_invocations=list(services.recent_failed_invocations(org=org)),
    )

    return render(request, "admin/dcr_integrations_ops/index.html", context)


@panel_config.permission_required("source_detail")
def source_detail(request, source_id):
    source = get_object_or_404(
        IntegrationSource.objects.select_related("organisation"),
        pk=source_id,
    )
    tools = list(source.tools.order_by("name")[:100])
    context = panel_config.get_context(
        request,
        title=source.name,
        source=source,
        tools=tools,
    )

    return render(request, "admin/dcr_integrations_ops/source_detail.html", context)


@require_POST
@panel_config.permission_required("source_rediscover")
def source_rediscover(request, source_id):
    source = get_object_or_404(IntegrationSource, pk=source_id)

    try:
        count = services.rediscover(source)
        record_staff_ops_action(
            request=request,
            action="integrations.source.rediscover",
            resource_type="integration_source",
            resource_id=str(source.id),
            organisation=source.organisation,
            metadata={"tool_count": count},
        )

        messages.success(
            request,
            f"Rediscovered {count} tool(s) for {source.name}.",
        )
    except Exception as exc:  # noqa: BLE001
        messages.error(request, f"Rediscover failed: {exc}")

    return redirect(
        reverse("dcr_integrations_ops:source_detail", kwargs={"source_id": source.id})
    )
