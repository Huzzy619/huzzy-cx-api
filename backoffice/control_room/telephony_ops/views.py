"""Staff pages for customers' phone setup."""

from django.shortcuts import get_object_or_404, render

from apps.telephony.models import SipTrunk

from . import services
from .conf import panel_config


@panel_config.permission_required("telephony_overview")
def index(request):
    search_query = request.GET.get("q", "").strip()
    org_query = request.GET.get("org", "").strip()
    tab = request.GET.get("tab", "problems").strip() or "problems"
    org = services.resolve_org(org_query) if org_query else None
    metrics = services.telephony_metrics(org=org)
    context = panel_config.get_context(
        request,
        title="Telephony Ops",
        metrics=metrics,
        search_query=search_query,
        org_query=org_query,
        filtered_org=org,
        tab=tab,
        problem_trunks=list(services.problem_trunks(org=org)),
        trunks=list(services.search_trunks(search_query, org=org)),
        dids=list(services.search_dids(search_query, org=org)),
        whatsapp=list(services.whatsapp_problems(org=org)),
    )

    return render(request, "admin/dcr_telephony_ops/index.html", context)


@panel_config.permission_required("trunk_detail")
def trunk_detail(request, trunk_id):
    trunk = get_object_or_404(
        SipTrunk.objects.select_related("organisation", "contact_centre"),
        pk=trunk_id,
    )
    dids = list(trunk.dids.select_related("voice_agent_version").order_by("e164"))
    context = panel_config.get_context(
        request,
        title=trunk.name,
        trunk=trunk,
        dids=dids,
    )

    return render(request, "admin/dcr_telephony_ops/trunk_detail.html", context)
