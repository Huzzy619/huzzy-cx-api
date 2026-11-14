"""Backoffice section dashboards (plain sync admin views, like the DCR panels)."""

from __future__ import annotations

from django.contrib import admin, messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from backoffice.dashboard import (
    DAY_OPTIONS,
    DEFAULT_DAYS,
    overview_payload,
    selected_days,
)
from backoffice.permissions import can_view
from backoffice.sections.catalog import SECTIONS_BY_SLUG, sections_nav
from backoffice.sections.registry import section_payload


@staff_member_required
def section_dashboard(request: HttpRequest, slug: str) -> HttpResponse:
    section = SECTIONS_BY_SLUG.get(slug)
    if section is None:
        raise Http404("Unknown section")
    if not can_view(*section.view_models)(request):
        raise PermissionDenied

    days = selected_days(request)
    context = {
        **admin.site.each_context(request),
        "title": section.title,
        "content_title": section.title,
        "section": section,
        "sections_nav": sections_nav(request, section.slug),
        "days": days,
        "day_options": DAY_OPTIONS,
        "refresh_url": reverse("backoffice-cache-refresh"),
        "refresh_target": section.slug,
        **section_payload(section, days),
    }
    return TemplateResponse(request, "backoffice/sections/section.html", context)


@require_POST
@staff_member_required
def cache_refresh(request: HttpRequest) -> HttpResponse:
    target = request.POST.get("target", "overview")
    try:
        days = int(request.POST.get("days", DEFAULT_DAYS))
    except TypeError, ValueError:
        days = DEFAULT_DAYS
    if days not in DAY_OPTIONS:
        days = DEFAULT_DAYS

    if target == "overview":
        overview_payload(days, force=True)
        fallback = reverse("admin:index")
    else:
        section = SECTIONS_BY_SLUG.get(target)
        if section is None:
            raise Http404("Unknown section")
        if not can_view(*section.view_models)(request):
            raise PermissionDenied
        section_payload(section, days, force=True)
        fallback = reverse(section.url_name)

    messages.success(request, "Dashboard figures refreshed.")
    next_url = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        next_url = f"{fallback}?days={days}"
    return redirect(next_url)
