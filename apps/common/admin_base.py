"""Shared Unfold admin building blocks for every app's ``admin.py``."""

from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.html import format_html
from unfold.admin import ModelAdmin, StackedInline, TabularInline
from unfold.contrib.filters.admin import (
    AutocompleteSelectFilter,
    ChoicesDropdownFilter,
    RangeDateTimeFilter,
    RangeNumericFilter,
    RelatedDropdownFilter,
)
from unfold.decorators import display

__all__ = [
    "AutocompleteSelectFilter",
    "BaseAdmin",
    "BaseStackedInline",
    "BaseTabularInline",
    "CREATED_FILTER",
    "ChoicesDropdownFilter",
    "ORG_FILTER",
    "RangeDateTimeFilter",
    "RangeNumericFilter",
    "ReadOnlyAdminMixin",
    "ReadOnlyInlineMixin",
    "RelatedDropdownFilter",
    "STATUS_LABELS",
    "TIMESTAMPS",
    "action_redirect",
    "admin_change_link",
    "admin_change_url",
    "confirm_dialog",
    "date_range",
    "dropdown",
    "number_range",
    "related_dropdown",
    "status_badge",
]

TIMESTAMPS = ("id", "created_at", "updated_at")

ORG_FILTER = ("organisation", AutocompleteSelectFilter)
CREATED_FILTER = ("created_at", RangeDateTimeFilter)


def dropdown(field_name: str) -> tuple:
    """``list_filter`` entry rendering a choices field as an Unfold dropdown."""
    return (field_name, ChoicesDropdownFilter)


def related_dropdown(field_name: str) -> tuple:
    return (field_name, RelatedDropdownFilter)


def date_range(field_name: str) -> tuple:
    return (field_name, RangeDateTimeFilter)


def number_range(field_name: str) -> tuple:
    return (field_name, RangeNumericFilter)


# Status value → Unfold label variant. Unknown values render as a neutral label.
STATUS_LABELS: dict[str, str] = {
    **dict.fromkeys(
        (
            "active",
            "healthy",
            "connected",
            "completed",
            "succeeded",
            "success",
            "published",
            "delivered",
            "available",
            "verified",
            "accepted",
            "sent",
            "read",
            "enabled",
            "approved",
            "resolved",
            "live",
            "consumed",
        ),
        "success",
    ),
    **dict.fromkeys(
        (
            "running",
            "in_progress",
            "dialing",
            "ringing",
            "routing",
            "queued",
            "scheduled",
            "processing",
            "initializing",
            "reserved",
            "offered",
            "received",
            "executing",
            "test",
            "reviewed",
            "ready",
            "open",
        ),
        "info",
    ),
    **dict.fromkeys(
        (
            "pending",
            "provisioning",
            "degraded",
            "paused",
            "draft",
            "requested",
            "invited",
            "unknown",
            "pending_approval",
            "proposed",
            "on_hold",
            "timed_out",
            "overflowed",
            "abandoned",
            "staging",
            "skipped",
            "superseded",
            "edited",
            "wrap_up",
            "after_call_work",
            "busy",
            "away",
            "transferring",
            "created",
        ),
        "warning",
    ),
    **dict.fromkeys(
        (
            "failed",
            "error",
            "dead",
            "disabled",
            "suspended",
            "rejected",
            "timeout",
            "blocked_security",
            "locked_out",
            "denied",
            "cancelled",
            "deactivated",
            "offboarded",
            "revoked",
            "expired",
            "locked",
            "purged",
            "closed",
            "high_risk",
        ),
        "danger",
    ),
}


def status_badge(field_name: str, description: str | None = None, *, labels=None):
    """ModelAdmin display method rendering a choices field as an Unfold label.

    Usage in a ModelAdmin body: ``status_label = status_badge("status")`` and
    list ``"status_label"`` in ``list_display``.
    """

    @display(
        description=description or field_name.replace("_", " ").capitalize(),
        ordering=field_name,
        label=labels or STATUS_LABELS,
    )
    def _display(self, obj):
        value = getattr(obj, field_name)
        if value in (None, ""):
            return None
        getter = getattr(obj, f"get_{field_name}_display", None)
        return (value, getter() if callable(getter) else value)

    return _display


def confirm_dialog(title: str, description: str, submit_text: str) -> dict:
    """Unfold ``ActionDialog``: the action only runs on the confirmed POST."""
    return {"title": title, "description": description, "form_submit_text": submit_text}


def action_redirect(request: HttpRequest, url: str) -> HttpResponse:
    """Redirect after an action; dialog actions are posted by htmx."""
    if request.headers.get("HX-Request"):
        return HttpResponse(headers={"HX-Redirect": str(url)})
    return redirect(url)


def admin_change_url(obj) -> str:
    return reverse(
        f"admin:{obj._meta.app_label}_{obj._meta.model_name}_change", args=[obj.pk]
    )


def admin_change_link(obj, text=None) -> str:
    """HTML link to ``obj``'s admin change page (empty when obj is None)."""
    if obj is None:
        return "—"
    return format_html(
        '<a href="{}" class="text-primary-600">{}</a>',
        admin_change_url(obj),
        text or obj,
    )


class BaseAdmin(ModelAdmin):
    """Unfold ModelAdmin with project defaults."""

    list_filter_submit = True
    warn_unsaved_form = True
    list_per_page = 50
    # Exact counts on large tables (interactions, events) are expensive.
    show_full_result_count = False

    def has_superuser_ops_permission(self, request: HttpRequest, obj=None) -> bool:
        """Gate for operational actions (retry, redrive, provision, rediscover)."""
        return bool(request.user.is_active and request.user.is_superuser)


class ReadOnlyAdminMixin:
    """Audit and log models: browse only, never edit from the admin."""

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ReadOnlyInlineMixin(ReadOnlyAdminMixin):
    extra = 0
    can_delete = False
    show_change_link = True


class BaseTabularInline(TabularInline):
    extra = 0
    show_change_link = True


class BaseStackedInline(StackedInline):
    extra = 0
    show_change_link = True


def register_unfold_auth_admins() -> None:
    """Re-register django.contrib.auth.Group with Unfold styling."""
    from django.contrib.auth.admin import GroupAdmin as DjangoGroupAdmin
    from django.contrib.auth.models import Group

    if admin.site.is_registered(Group):
        admin.site.unregister(Group)

    @admin.register(Group)
    class GroupAdmin(DjangoGroupAdmin, BaseAdmin):
        pass
