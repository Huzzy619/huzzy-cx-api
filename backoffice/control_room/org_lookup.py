"""Shared organisation lookup for control-room panels."""

from uuid import UUID

from django.db.models import Q

from apps.organisations.models import Organisation


def resolve_org(org_query: str = "") -> Organisation | None:
    org_query = (org_query or "").strip()
    if not org_query:
        return None

    filters = Q(slug__iexact=org_query) | Q(slug__icontains=org_query)

    try:
        filters |= Q(pk=UUID(org_query))
    except ValueError, TypeError:
        pass

    return Organisation.objects.filter(filters).order_by("slug").first()
