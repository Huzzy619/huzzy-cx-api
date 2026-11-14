from django.contrib import admin

from apps.audit.models import AuditEvent, SecurityAuditEvent
from apps.common.admin_base import (
    CREATED_FILTER,
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    ReadOnlyAdminMixin,
    date_range,
    dropdown,
    status_badge,
)


@admin.register(AuditEvent)
class AuditEventAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "action",
        "organisation",
        "actor_label",
        "actor_id",
        "resource_type",
        "resource_id",
        "occurred_at",
    )
    list_filter = (
        dropdown("actor_type"),
        "resource_type",
        ORG_FILTER,
        date_range("occurred_at"),
    )
    list_select_related = ("organisation",)
    search_fields = (
        "action",
        "resource_id",
        "actor_id",
        "organisation__slug",
        "correlation_id",
    )
    readonly_fields = ("id", "occurred_at", "metadata")
    date_hierarchy = "occurred_at"

    actor_label = status_badge(
        "actor_type",
        "Actor",
        labels={"user": "info", "ai": "primary", "system": "", "agent": "info"},
    )


@admin.register(SecurityAuditEvent)
class SecurityAuditEventAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "action_label",
        "organisation",
        "actor_id",
        "ip_address",
        "resource_type",
        "created_at",
    )
    list_filter = (dropdown("action"), ORG_FILTER, CREATED_FILTER)
    list_select_related = ("organisation",)
    search_fields = ("actor_id", "ip_address", "resource_id", "organisation__slug")
    readonly_fields = (*TIMESTAMPS, "payload")
    date_hierarchy = "created_at"

    action_label = status_badge(
        "action",
        "Action",
        labels={
            "auth.login.failed": "danger",
            "auth.mfa.failed": "danger",
            "security.isolation.breach_attempt": "danger",
            "auth.login.success": "success",
            "api_key.revoked": "warning",
            "auth.session.revoked": "warning",
            "user.suspended": "warning",
        },
    )
