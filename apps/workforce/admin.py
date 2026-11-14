from django.contrib import admin

from apps.common.admin_base import (
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    BaseTabularInline,
    ReadOnlyAdminMixin,
    date_range,
    dropdown,
    related_dropdown,
    status_badge,
)
from apps.workforce.models import (
    AgentActivity,
    AgentProfile,
    AgentSkill,
    AgentSkillAssignment,
    Team,
)


@admin.register(Team)
class TeamAdmin(BaseAdmin):
    list_display = ("name", "organisation", "lead", "created_at")
    list_filter = (ORG_FILTER,)
    list_select_related = ("organisation", "lead")
    search_fields = ("name", "organisation__slug")
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation", "lead")


class SkillAssignmentInline(BaseTabularInline):
    model = AgentSkillAssignment
    fields = ("skill", "proficiency")
    autocomplete_fields = ("skill",)
    show_change_link = False
    tab = True


@admin.register(AgentProfile)
class AgentProfileAdmin(BaseAdmin):
    list_display = (
        "membership",
        "organisation",
        "team",
        "status_label",
        "preferred_delivery",
        "max_concurrent_voice",
        "max_concurrent_chats",
    )
    list_filter = (
        dropdown("status"),
        dropdown("preferred_delivery"),
        related_dropdown("team"),
        ORG_FILTER,
    )
    list_select_related = ("organisation", "team", "membership__user")
    search_fields = ("membership__user__email", "sip_extension", "organisation__slug")
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation", "team")
    raw_id_fields = ("membership",)
    inlines = (SkillAssignmentInline,)

    status_label = status_badge("status")


@admin.register(AgentSkill)
class AgentSkillAdmin(BaseAdmin):
    list_display = ("name", "organisation", "description")
    list_filter = (ORG_FILTER,)
    list_select_related = ("organisation",)
    search_fields = ("name", "organisation__slug")
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation",)


@admin.register(AgentActivity)
class AgentActivityAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "agent",
        "organisation",
        "state_label",
        "reason",
        "started_at",
        "ended_at",
    )
    list_filter = (dropdown("state"), ORG_FILTER, date_range("started_at"))
    list_select_related = ("organisation", "agent__membership__user")
    search_fields = ("agent__membership__user__email", "reason")

    state_label = status_badge("state", "State")
