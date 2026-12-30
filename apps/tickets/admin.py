from django.contrib import admin

from apps.common.admin_base import (
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    dropdown,
    status_badge,
)
from apps.tickets.models import HelpDeskConnection, TicketType


@admin.register(HelpDeskConnection)
class HelpDeskConnectionAdmin(BaseAdmin):
    list_display = (
        "organisation",
        "provider",
        "account",
        "status_label",
        "last_sent_at",
    )
    list_filter = (dropdown("provider"), dropdown("status"), ORG_FILTER)
    list_select_related = ("organisation",)
    search_fields = ("organisation__name", "account")
    readonly_fields = TIMESTAMPS
    raw_id_fields = ("organisation", "tool", "connected_by")
    exclude = ("vault_secret_ref",)

    status_label = status_badge("status")


@admin.register(TicketType)
class TicketTypeAdmin(BaseAdmin):
    list_display = ("name", "organisation", "when_to_use", "position")
    list_filter = (ORG_FILTER,)
    list_select_related = ("organisation",)
    search_fields = ("name", "organisation__name")
    readonly_fields = TIMESTAMPS
    raw_id_fields = ("organisation",)
