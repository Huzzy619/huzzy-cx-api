from django.contrib import admin

from apps.common.admin_base import (
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    BaseTabularInline,
    ReadOnlyInlineMixin,
    dropdown,
    status_badge,
)
from apps.contact_centres.models import (
    ChannelConnection,
    ContactCentre,
    Queue,
    QueueRequirement,
)


class QueueInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = Queue
    fk_name = "contact_centre"
    fields = ("name", "routing_strategy", "max_wait_seconds", "is_active")
    readonly_fields = fields
    tab = True
    per_page = 20


class ChannelConnectionInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = ChannelConnection
    fields = ("channel", "provider", "inbound_number", "status")
    readonly_fields = fields
    tab = True
    per_page = 20


@admin.register(ContactCentre)
class ContactCentreAdmin(BaseAdmin):
    list_display = ("name", "organisation", "timezone", "is_active", "created_at")
    list_filter = ("is_active", ORG_FILTER)
    list_select_related = ("organisation",)
    search_fields = ("name", "organisation__slug")
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation",)
    inlines = (QueueInline, ChannelConnectionInline)


class QueueRequirementInline(BaseTabularInline):
    model = QueueRequirement
    fields = ("skill", "min_proficiency")
    autocomplete_fields = ("skill",)
    show_change_link = False
    tab = True


@admin.register(Queue)
class QueueAdmin(BaseAdmin):
    list_display = (
        "name",
        "organisation",
        "contact_centre",
        "routing_strategy",
        "max_wait_seconds",
        "overflow_action",
        "is_active",
    )
    list_filter = (
        dropdown("routing_strategy"),
        dropdown("overflow_action"),
        "is_active",
        ORG_FILTER,
    )
    list_select_related = ("organisation", "contact_centre")
    search_fields = ("name", "organisation__slug")
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation", "contact_centre", "overflow_queue")
    inlines = (QueueRequirementInline,)


@admin.register(ChannelConnection)
class ChannelConnectionAdmin(BaseAdmin):
    list_display = (
        "channel",
        "organisation",
        "contact_centre",
        "provider",
        "inbound_number",
        "status_label",
    )
    list_filter = (dropdown("channel"), dropdown("status"), ORG_FILTER)
    list_select_related = ("organisation", "contact_centre")
    search_fields = (
        "inbound_number",
        "provider",
        "provider_account_id",
        "organisation__slug",
    )
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation", "contact_centre")
    exclude = ("credential_reference",)

    status_label = status_badge("status")
