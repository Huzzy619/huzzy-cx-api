from django.contrib import admin

from apps.common.admin_base import (
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    dropdown,
    status_badge,
)
from apps.connections.models import CrmConnection, CrmRecord


@admin.register(CrmConnection)
class CrmConnectionAdmin(BaseAdmin):
    list_display = (
        "organisation",
        "provider",
        "account_name",
        "status_label",
        "read_to",
    )
    list_filter = (dropdown("provider"), dropdown("status"), ORG_FILTER)
    list_select_related = ("organisation",)
    search_fields = ("organisation__name", "account_name")
    readonly_fields = TIMESTAMPS
    raw_id_fields = ("organisation", "connected_by")
    exclude = ("vault_secret_ref", "read_cursor")

    status_label = status_badge("status")


@admin.register(CrmRecord)
class CrmRecordAdmin(BaseAdmin):
    list_display = ("interaction", "organisation", "status_label", "error", "sent_at")
    list_filter = (dropdown("status"), ORG_FILTER)
    list_select_related = ("organisation", "interaction")
    search_fields = ("organisation__name", "outside_id")
    readonly_fields = TIMESTAMPS
    raw_id_fields = ("organisation", "connection", "interaction", "person")

    status_label = status_badge("status")
