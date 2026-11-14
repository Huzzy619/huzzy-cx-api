from django.contrib import admin, messages
from django.utils import timezone
from unfold.decorators import action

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
from apps.developer.models import (
    APIKey,
    ServiceAccount,
    WebhookHealth,
    WebhookSendAudit,
)


@admin.register(APIKey)
class APIKeyAdmin(BaseAdmin):
    list_display = (
        "name",
        "organisation",
        "key_prefix",
        "environment_label",
        "is_active",
        "last_used_at",
        "expires_at",
    )
    list_filter = (
        dropdown("environment"),
        "is_active",
        ORG_FILTER,
        date_range("last_used_at"),
    )
    list_select_related = ("organisation",)
    search_fields = ("name", "key_prefix", "organisation__slug")
    readonly_fields = (
        *TIMESTAMPS,
        "key_prefix",
        "last_used_at",
        "revoked_at",
        "created_by",
    )
    autocomplete_fields = ("organisation",)
    # Never render the stored hash.
    exclude = ("key_hash",)
    actions = ("revoke_keys",)

    environment_label = status_badge(
        "environment", labels={"live": "danger", "test": "info"}
    )

    @action(description="Revoke selected keys", permissions=["superuser_ops"])
    def revoke_keys(self, request, queryset):
        count = queryset.filter(revoked_at__isnull=True).update(
            is_active=False, revoked_at=timezone.now()
        )
        self.message_user(request, f"Revoked {count} key(s).", messages.SUCCESS)


@admin.register(ServiceAccount)
class ServiceAccountAdmin(BaseAdmin):
    list_display = ("name", "organisation", "service_type", "client_id", "is_active")
    list_filter = (dropdown("service_type"), "is_active", ORG_FILTER)
    list_select_related = ("organisation",)
    search_fields = ("name", "client_id", "organisation__slug")
    readonly_fields = (*TIMESTAMPS, "client_id")
    autocomplete_fields = ("organisation",)
    exclude = ("secret_hash",)


@admin.register(WebhookHealth)
class WebhookHealthAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "organisation",
        "status_label",
        "last_event_type",
        "last_failure_at",
        "updated_at",
    )
    list_filter = (dropdown("status"), ORG_FILTER, date_range("last_failure_at"))
    list_select_related = ("organisation",)
    search_fields = ("organisation__slug", "endpoint_id", "last_message")
    readonly_fields = TIMESTAMPS

    status_label = status_badge("status")


@admin.register(WebhookSendAudit)
class WebhookSendAuditAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "event_type",
        "organisation",
        "status_label",
        "attempts",
        "outbox_id",
        "created_at",
    )
    list_filter = (dropdown("status"), "event_type", ORG_FILTER, CREATED_FILTER)
    list_select_related = ("organisation",)
    search_fields = ("event_type", "outbox_id", "svix_msg_id", "organisation__slug")
    readonly_fields = TIMESTAMPS

    status_label = status_badge("status")
