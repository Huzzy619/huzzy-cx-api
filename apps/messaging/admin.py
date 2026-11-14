from django.contrib import admin

from apps.common.admin_base import (
    CREATED_FILTER,
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    BaseTabularInline,
    ReadOnlyAdminMixin,
    ReadOnlyInlineMixin,
    date_range,
    dropdown,
    status_badge,
)
from apps.messaging.models import (
    ConversationSession,
    Message,
    MessageAsset,
    MessageTemplate,
    MessagingChannel,
)


class MessageTemplateInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = MessageTemplate
    fields = ("name", "locale", "status")
    readonly_fields = fields
    tab = True
    per_page = 20


@admin.register(MessagingChannel)
class MessagingChannelAdmin(BaseAdmin):
    list_display = (
        "name",
        "organisation",
        "channel_type",
        "provider_type",
        "status_label",
        "display_address",
    )
    list_filter = (
        dropdown("channel_type"),
        dropdown("provider_type"),
        dropdown("status"),
        ORG_FILTER,
    )
    list_select_related = ("organisation",)
    search_fields = ("name", "phone_number_id", "display_address", "organisation__slug")
    readonly_fields = (*TIMESTAMPS, "last_error")
    autocomplete_fields = ("organisation",)
    raw_id_fields = ("contact_centre", "channel_connection")
    exclude = (
        "access_token_vault_ref",
        "signing_secret_vault_ref",
        "webhook_verify_token",
    )
    inlines = (MessageTemplateInline,)

    status_label = status_badge("status")


@admin.register(ConversationSession)
class ConversationSessionAdmin(BaseAdmin):
    list_display = (
        "customer_key",
        "channel",
        "organisation",
        "window_started_at",
        "window_expires_at",
        "last_customer_message_at",
    )
    list_filter = (ORG_FILTER, date_range("window_expires_at"))
    list_select_related = ("organisation", "channel")
    search_fields = ("customer_key",)
    readonly_fields = TIMESTAMPS
    raw_id_fields = ("organisation", "channel", "interaction")


class MessageAssetInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = MessageAsset
    fields = ("mime_type", "size_bytes", "object_key")
    readonly_fields = fields


@admin.register(Message)
class MessageAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "id",
        "organisation",
        "channel",
        "direction",
        "status_label",
        "provider_message_id",
        "created_at",
    )
    list_filter = (
        dropdown("direction"),
        dropdown("status"),
        ORG_FILTER,
        CREATED_FILTER,
    )
    list_select_related = ("organisation", "channel")
    search_fields = ("provider_message_id", "idempotency_key", "interaction__id")
    inlines = (MessageAssetInline,)

    status_label = status_badge("status")


@admin.register(MessageAsset)
class MessageAssetAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "id",
        "organisation",
        "mime_type",
        "size_bytes",
        "object_key",
        "created_at",
    )
    list_filter = (ORG_FILTER, CREATED_FILTER)
    list_select_related = ("organisation",)
    search_fields = ("object_key", "provider_media_id")


@admin.register(MessageTemplate)
class MessageTemplateAdmin(BaseAdmin):
    list_display = ("name", "organisation", "channel", "locale", "status_label")
    list_filter = (ORG_FILTER, "locale")
    list_select_related = ("organisation", "channel")
    search_fields = ("name",)
    readonly_fields = TIMESTAMPS
    raw_id_fields = ("organisation", "channel")

    status_label = status_badge("status")
