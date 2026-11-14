"""Unfold DASHBOARD_CALLBACK and ENVIRONMENT callbacks."""

from __future__ import annotations

from django.conf import settings
from django.http import HttpRequest
from django.urls import reverse

from backoffice.cache import cache_key, remember_json
from backoffice.sections.catalog import sections_nav

DAY_OPTIONS = (7, 14, 30)
DEFAULT_DAYS = 7

_ENVIRONMENTS = {
    "production": ("Production", "danger", ""),
    "prod": ("Production", "danger", ""),
    "staging": ("Staging", "warning", "[STAGING] "),
    "development": ("Development", "info", "[DEV] "),
    "dev": ("Development", "info", "[DEV] "),
    "local": ("Local", "info", "[LOCAL] "),
    "test": ("Test", "info", "[TEST] "),
}


def _environment():
    name = (getattr(settings, "ADMIN_ENVIRONMENT", "") or "").strip().lower()
    if not name:
        name = "development" if settings.DEBUG else ""
    return _ENVIRONMENTS.get(name)


def environment_callback(request: HttpRequest):
    env = _environment()
    return [env[0], env[1]] if env else None


def environment_title_prefix(request: HttpRequest) -> str | None:
    env = _environment()
    return env[2] or None if env else None


def selected_days(request: HttpRequest) -> int:
    try:
        days = int(request.GET.get("days", DEFAULT_DAYS))
    except TypeError, ValueError:
        return DEFAULT_DAYS
    return days if days in DAY_OPTIONS else DEFAULT_DAYS


def overview_payload(days: int, *, force: bool = False) -> dict:
    from backoffice.metrics.overview import build_overview

    return remember_json(
        cache_key("overview", days), lambda: build_overview(days), force=force
    )


def dashboard_callback(request: HttpRequest, context: dict) -> dict:
    days = selected_days(request)
    payload = overview_payload(days)
    context.update(
        {
            "title": "Operations dashboard",
            "content_title": "Operations dashboard",
            "days": days,
            "day_options": DAY_OPTIONS,
            "refresh_url": reverse("backoffice-cache-refresh"),
            "refresh_target": "overview",
            "sections_nav": sections_nav(request),
            **payload,
        }
    )
    return context
