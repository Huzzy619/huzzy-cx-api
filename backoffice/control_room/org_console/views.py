"""Staff pages for looking up an organisation and its conversations."""

from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from apps.organisations.models import Organisation

from . import services
from .conf import panel_config


@panel_config.permission_required("org_list")
def index(request):
    search_query = request.GET.get("q", "").strip()
    interaction_query = request.GET.get("interaction", "").strip()
    if interaction_query:
        interaction = services.find_interaction(interaction_query)
        if interaction is not None:
            return redirect(
                reverse(
                    "dcr_org_console:interaction_detail",
                    kwargs={"interaction_id": interaction.id},
                )
            )

    organisations = list(services.search_organisations(search_query))
    total = Organisation.objects.count()
    context = panel_config.get_context(
        request,
        title="Org Console",
        organisations=organisations,
        result_count=len(organisations),
        organisation_count=total,
        search_query=search_query,
        interaction_query=interaction_query,
        interaction_not_found=bool(interaction_query),
    )

    return render(request, "admin/dcr_org_console/index.html", context)


@panel_config.permission_required("org_detail")
def detail(request, org_id):
    organisation = get_object_or_404(Organisation, pk=org_id)
    snapshot = services.organisation_snapshot(organisation)
    context = panel_config.get_context(
        request,
        title=organisation.name,
        **snapshot,
    )

    return render(request, "admin/dcr_org_console/detail.html", context)


@panel_config.permission_required("interaction_detail")
def interaction_detail(request, interaction_id):
    from apps.interactions.models import Interaction

    interaction = get_object_or_404(
        Interaction.objects.select_related("organisation", "customer", "queue"),
        pk=interaction_id,
    )
    payload = services.interaction_investigation(interaction)
    context = panel_config.get_context(
        request,
        title=f"Interaction {interaction.id}",
        **payload,
    )

    return render(request, "admin/dcr_org_console/interaction_detail.html", context)
