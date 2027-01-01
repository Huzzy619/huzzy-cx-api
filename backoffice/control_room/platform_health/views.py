"""Staff pages for platform health and events that failed to send."""

from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.common.staff_ops_audit import record_staff_ops_action

from . import services
from .conf import panel_config


@panel_config.permission_required("health_overview")
def index(request):
    status = request.GET.get("status", "").strip()
    org_query = request.GET.get("org", "").strip()
    org = services.resolve_org(org_query) if org_query else None
    metrics = services.health_metrics(org=org)
    context = panel_config.get_context(
        request,
        title="Platform Health",
        metrics=metrics,
        status_filter=status,
        org_query=org_query,
        filtered_org=org,
        outbox_events=list(services.outbox_events(status=status, org=org)),
        webhook_rows=list(services.webhook_health_rows(org=org)),
        stuck_dials=list(services.stuck_dial_attempts(org=org)),
        webhook_send_failures=list(services.recent_webhook_send_failures(org=org)),
        failure_chart=services.failure_trend_chart(org=org),
    )

    return render(request, "admin/dcr_platform_health/index.html", context)


@require_POST
@panel_config.permission_required("outbox_redrive")
def outbox_redrive(request):
    try:
        count = services.redrive_failed_outbox()
        record_staff_ops_action(
            request=request,
            action="platform.outbox.redrive",
            resource_type="outbox_event",
            resource_id="",
            organisation=None,
            metadata={"count": count},
        )

        messages.success(
            request,
            f"Returned {count} FAILED outbox event(s) to PENDING.",
        )
    except Exception as exc:  # noqa: BLE001
        messages.error(request, f"Redrive failed: {exc}")

    return redirect(reverse("dcr_platform_health:index"))
