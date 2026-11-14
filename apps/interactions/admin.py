from django.contrib import admin
from django.shortcuts import redirect
from django.urls import reverse
from unfold.decorators import action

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
    number_range,
    status_badge,
)
from apps.interactions.models import (
    CallRecording,
    CallTranscript,
    Interaction,
    InteractionAssignment,
    InteractionEvent,
    InteractionParticipant,
    InteractionSummary,
    PostCallPipelineJob,
    QualityEvaluation,
)


class ParticipantInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = InteractionParticipant
    fields = ("participant_type", "participant_reference", "joined_at", "left_at")
    readonly_fields = fields
    show_change_link = False
    tab = True


class EventInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = InteractionEvent
    fields = ("event_type", "source", "source_event_id", "occurred_at", "processed_at")
    readonly_fields = fields
    ordering = ("-received_at",)
    show_change_link = False
    tab = True
    per_page = 25


class AssignmentInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = InteractionAssignment
    fields = ("queue", "agent", "status", "assigned_at", "ended_at", "reason")
    readonly_fields = fields
    show_change_link = False
    tab = True
    per_page = 20


class SummaryInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = InteractionSummary
    fields = ("version", "status", "review_status", "primary_intent", "model_name")
    readonly_fields = fields
    tab = True


class RecordingInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = CallRecording
    fields = (
        "status",
        "duration_seconds",
        "storage_kind",
        "retention_due_at",
        "purged_at",
    )
    readonly_fields = fields
    tab = True


@admin.register(Interaction)
class InteractionAdmin(BaseAdmin):
    list_display = (
        "id",
        "organisation",
        "channel_label",
        "direction",
        "status_label",
        "ai_label",
        "started_at",
        "created_at",
    )
    list_filter = (
        dropdown("channel"),
        dropdown("direction"),
        dropdown("status"),
        dropdown("ai_enrichment_status"),
        "is_simulation",
        ORG_FILTER,
        date_range("started_at"),
        CREATED_FILTER,
    )
    list_select_related = ("organisation",)
    search_fields = (
        "id",
        "organisation__slug",
        "provider_call_id",
        "from_number",
        "to_number",
    )
    readonly_fields = (*TIMESTAMPS, "correlation_id")
    raw_id_fields = (
        "organisation",
        "customer",
        "queue",
        "contact_centre",
        "channel_connection",
        "assigned_agent",
        "assigned_user",
    )
    fieldsets = (
        (
            "Interaction",
            {
                "classes": ["tab"],
                "fields": (
                    "organisation",
                    "contact_centre",
                    "channel_connection",
                    "channel",
                    "direction",
                    "status",
                    "disposition_code",
                    "is_simulation",
                ),
            },
        ),
        (
            "Parties",
            {
                "classes": ["tab"],
                "fields": (
                    "customer",
                    "customer_ref",
                    "customer_verified",
                    "from_number",
                    "to_number",
                    "queue",
                    "assigned_agent",
                    "assigned_user",
                ),
            },
        ),
        (
            "Timeline",
            {
                "classes": ["tab"],
                "fields": (
                    "started_at",
                    "answered_at",
                    "ended_at",
                    "ai_enrichment_status",
                ),
            },
        ),
        (
            "System",
            {
                "classes": ["tab"],
                "fields": (
                    *TIMESTAMPS,
                    "correlation_id",
                    "provider_call_id",
                    "metadata",
                ),
            },
        ),
    )
    inlines = (
        ParticipantInline,
        AssignmentInline,
        EventInline,
        SummaryInline,
        RecordingInline,
    )
    actions_row = ("investigate",)
    actions_detail = ("investigate",)

    channel_label = status_badge(
        "channel",
        labels={"voice": "info", "whatsapp": "success", "webchat": "warning"},
    )
    status_label = status_badge("status")
    ai_label = status_badge("ai_enrichment_status", "AI enrichment")

    @action(
        description="Investigate in Org Console",
        icon="troubleshoot",
        url_path="investigate",
    )
    def investigate(self, request, object_id):
        return redirect(reverse("dcr_org_console:interaction_detail", args=[object_id]))


@admin.register(InteractionEvent)
class InteractionEventAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "event_type",
        "source",
        "interaction",
        "organisation",
        "occurred_at",
        "received_at",
    )
    list_filter = (dropdown("source"), ORG_FILTER, date_range("received_at"))
    list_select_related = ("organisation",)
    search_fields = ("event_type", "source_event_id", "interaction__id")


@admin.register(InteractionSummary)
class InteractionSummaryAdmin(BaseAdmin):
    list_display = (
        "interaction",
        "organisation",
        "version",
        "status_label",
        "review_label",
        "primary_intent",
        "created_at",
    )
    list_filter = (
        dropdown("status"),
        dropdown("review_status"),
        ORG_FILTER,
        CREATED_FILTER,
    )
    list_select_related = ("organisation",)
    search_fields = ("interaction__id", "primary_intent", "issue_category")
    readonly_fields = TIMESTAMPS
    raw_id_fields = ("organisation", "interaction", "reviewed_by")

    status_label = status_badge("status")
    review_label = status_badge("review_status", "Review")


@admin.register(QualityEvaluation)
class QualityEvaluationAdmin(BaseAdmin):
    list_display = (
        "interaction",
        "organisation",
        "rubric_key",
        "total_score",
        "status_label",
    )
    list_filter = (dropdown("status"), ORG_FILTER, number_range("total_score"))
    list_select_related = ("organisation",)
    search_fields = ("interaction__id", "rubric_key")
    readonly_fields = TIMESTAMPS
    raw_id_fields = ("organisation", "interaction")

    status_label = status_badge("status")


@admin.register(PostCallPipelineJob)
class PostCallPipelineJobAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "interaction",
        "organisation",
        "source",
        "stage",
        "status_label",
        "input_tokens",
        "output_tokens",
        "estimated_cost_usd",
        "created_at",
    )
    list_filter = (
        dropdown("status"),
        dropdown("stage"),
        dropdown("source"),
        ORG_FILTER,
        number_range("estimated_cost_usd"),
        CREATED_FILTER,
    )
    list_select_related = ("organisation",)
    search_fields = ("interaction__id",)

    status_label = status_badge("status")


@admin.register(CallRecording)
class CallRecordingAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "interaction",
        "organisation",
        "status_label",
        "duration_seconds",
        "retention_due_at",
        "purged_at",
    )
    list_filter = (dropdown("status"), ORG_FILTER, date_range("retention_due_at"))
    list_select_related = ("organisation",)
    search_fields = ("interaction__id", "object_key")

    status_label = status_badge("status")


@admin.register(CallTranscript)
class CallTranscriptAdmin(ReadOnlyAdminMixin, BaseAdmin):
    list_display = (
        "interaction",
        "organisation",
        "format",
        "word_count",
        "status_label",
        "retention_due_at",
    )
    list_filter = (dropdown("status"), dropdown("format"), ORG_FILTER)
    list_select_related = ("organisation",)
    search_fields = ("interaction__id", "storage_key")

    status_label = status_badge("status")
