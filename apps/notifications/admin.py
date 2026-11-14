from django.contrib import admin

from apps.common.admin_base import (
    CREATED_FILTER,
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    BaseTabularInline,
    ReadOnlyAdminMixin,
    ReadOnlyInlineMixin,
    dropdown,
    status_badge,
)
from apps.notifications.models import (
    MessageLog,
    NotificationDispatch,
    NotificationInboxItem,
    NotificationPreference,
    NotificationRule,
)

SEVERITY_LABELS = {
    "low": "info",
    "normal": "info",
    "high": "warning",
    "urgent": "danger",
}


@admin.register(NotificationRule)
class NotificationRuleAdmin(BaseAdmin):
    list_display = (
        "event_type",
        "organisation",
        "severity_label",
        "debounce_seconds",
        "is_active",
    )
    list_filter = (dropdown("severity"), "is_active", "cascade_if_offline", ORG_FILTER)
    list_select_related = ("organisation",)
    search_fields = ("event_type", "title_template")
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation",)

    severity_label = status_badge("severity", labels=SEVERITY_LABELS)


class DispatchInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = NotificationDispatch
    fields = ("channel", "status", "provider", "provider_message_id", "created_at")
    readonly_fields = fields
    show_change_link = False


@admin.register(NotificationInboxItem)
class NotificationInboxItemAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "title",
        "user",
        "organisation",
        "rule",
        "read_at",
        "expires_at",
        "created_at",
    )
    list_filter = (ORG_FILTER, CREATED_FILTER)
    list_select_related = ("organisation", "user", "rule")
    search_fields = ("title", "user__email")
    inlines = (DispatchInline,)


@admin.register(MessageLog)
class MessageLogAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "recipient",
        "channel",
        "template",
        "status_label",
        "provider",
        "attempts",
        "sent_at",
        "created_at",
    )
    list_filter = (
        dropdown("channel"),
        dropdown("status"),
        "provider",
        ORG_FILTER,
        CREATED_FILTER,
    )
    list_select_related = ("organisation",)
    search_fields = ("recipient", "template", "provider_message_id", "dedupe_key")

    status_label = status_badge("status")


@admin.register(NotificationPreference)
class NotificationPreferenceAdmin(BaseAdmin):
    list_display = (
        "user",
        "organisation",
        "sms_opt_out",
        "email_opt_out",
        "quiet_start",
        "quiet_end",
    )
    list_filter = ("sms_opt_out", "email_opt_out", ORG_FILTER)
    list_select_related = ("organisation", "user")
    search_fields = ("user__email",)
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation", "user")
