from django.contrib import admin
from unfold.decorators import display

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
from apps.voice_agents.models import (
    CloudSimulationRun,
    IdentityVerificationAttempt,
    VoiceAgent,
    VoiceAgentScenarioGroup,
    VoiceAgentVersion,
    VoiceSession,
    VoiceToolInvocation,
)


class VoiceAgentVersionInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = VoiceAgentVersion
    fields = ("version", "status", "published_at", "published_by")
    readonly_fields = fields
    ordering = ("-version",)
    tab = True
    per_page = 20


class ScenarioGroupInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = VoiceAgentScenarioGroup
    fields = ("name", "is_builtin", "updated_at")
    readonly_fields = fields
    tab = True


@admin.register(VoiceAgent)
class VoiceAgentAdmin(BaseAdmin):
    list_display = (
        "agent_header",
        "organisation",
        "status_label",
        "active_version",
        "updated_at",
    )
    list_filter = (dropdown("status"), ORG_FILTER)
    list_select_related = ("organisation", "active_version")
    search_fields = ("name", "organisation__slug", "id")
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation",)
    raw_id_fields = ("contact_centre", "active_version")
    inlines = (VoiceAgentVersionInline, ScenarioGroupInline)

    status_label = status_badge("status")

    @display(description="Agent", header=True, ordering="name")
    def agent_header(self, obj):
        return obj.name, obj.organisation.slug, obj.name[:2].upper()


@admin.register(VoiceAgentVersion)
class VoiceAgentVersionAdmin(BaseAdmin):
    list_display = (
        "voice_agent",
        "version",
        "status_label",
        "published_at",
        "published_by",
    )
    list_filter = (dropdown("status"), date_range("published_at"))
    list_select_related = ("voice_agent", "published_by")
    search_fields = ("voice_agent__name", "id")
    readonly_fields = (*TIMESTAMPS, "config")
    raw_id_fields = ("voice_agent", "published_by")
    fieldsets = (
        (
            "Version",
            {
                "classes": ["tab"],
                "fields": (
                    "voice_agent",
                    "version",
                    "status",
                    "published_at",
                    "published_by",
                ),
            },
        ),
        ("Config", {"classes": ["tab"], "fields": ("config",)}),
        ("System", {"classes": ["tab"], "fields": TIMESTAMPS}),
    )

    status_label = status_badge("status")


class ToolInvocationInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = VoiceToolInvocation
    fields = ("tool_name", "status", "error_code", "completed_at")
    readonly_fields = fields
    tab = True
    per_page = 20


class VerificationAttemptInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = IdentityVerificationAttempt
    fields = ("method", "status", "attempt_number", "failure_reason", "created_at")
    readonly_fields = fields
    tab = True


@admin.register(VoiceSession)
class VoiceSessionAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "id",
        "organisation",
        "status_label",
        "auth_label",
        "room_name",
        "termination_reason",
        "started_at",
    )
    list_filter = (
        dropdown("status"),
        dropdown("authentication_status"),
        ORG_FILTER,
        date_range("started_at"),
    )
    list_select_related = ("organisation",)
    search_fields = (
        "id",
        "organisation__slug",
        "room_name",
        "engine_session_reference",
    )
    inlines = (ToolInvocationInline, VerificationAttemptInline)

    status_label = status_badge("status")
    auth_label = status_badge("authentication_status", "Identity")


@admin.register(VoiceToolInvocation)
class VoiceToolInvocationAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "tool_name",
        "organisation",
        "status_label",
        "error_code",
        "created_at",
    )
    list_filter = (dropdown("status"), ORG_FILTER, CREATED_FILTER)
    list_select_related = ("organisation",)
    search_fields = ("tool_name", "idempotency_key", "error_code")

    status_label = status_badge("status")


@admin.register(IdentityVerificationAttempt)
class IdentityVerificationAttemptAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "voice_session",
        "organisation",
        "method",
        "status_label",
        "attempt_number",
        "failure_reason",
        "created_at",
    )
    list_filter = (dropdown("status"), ORG_FILTER, CREATED_FILTER)
    list_select_related = ("organisation",)
    search_fields = ("voice_session__id", "failure_reason")

    status_label = status_badge("status")


@admin.register(CloudSimulationRun)
class CloudSimulationRunAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "voice_agent",
        "organisation",
        "mode",
        "status_label",
        "credits_held",
        "credits_settled",
        "created_at",
    )
    list_filter = (
        dropdown("status"),
        dropdown("mode"),
        "credits_settled",
        ORG_FILTER,
        CREATED_FILTER,
    )
    list_select_related = ("organisation", "voice_agent")
    search_fields = ("livekit_run_id", "voice_agent__name")

    status_label = status_badge("status")
