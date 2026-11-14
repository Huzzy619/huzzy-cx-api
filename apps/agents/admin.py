from django.contrib import admin

from apps.agents.models import (
    AgentQueueMembership,
    SupervisorIntervention,
    WorkspaceClientSession,
)
from apps.common.admin_base import (
    CREATED_FILTER,
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    ReadOnlyAdminMixin,
    dropdown,
    related_dropdown,
)


@admin.register(AgentQueueMembership)
class AgentQueueMembershipAdmin(BaseAdmin):
    list_display = ("agent", "queue", "organisation", "priority")
    list_filter = (related_dropdown("queue"), ORG_FILTER)
    list_select_related = ("organisation", "queue", "agent__membership__user")
    search_fields = ("agent__membership__user__email", "queue__name")
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation", "agent", "queue")


@admin.register(WorkspaceClientSession)
class WorkspaceClientSessionAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "user",
        "organisation",
        "client_type",
        "connection_id",
        "created_at",
        "disconnected_at",
    )
    list_filter = (dropdown("client_type"), ORG_FILTER, CREATED_FILTER)
    list_select_related = ("organisation", "user")
    search_fields = ("user__email", "connection_id")


@admin.register(SupervisorIntervention)
class SupervisorInterventionAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = ("interaction", "supervisor", "organisation", "action", "created_at")
    list_filter = ("action", ORG_FILTER, CREATED_FILTER)
    list_select_related = ("organisation", "supervisor")
    search_fields = ("interaction__id", "supervisor__email")
