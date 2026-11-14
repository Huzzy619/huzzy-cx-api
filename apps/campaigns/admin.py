from django.contrib import admin
from unfold.decorators import display

from apps.campaigns.models import (
    CallbackRequest,
    CampaignAudience,
    CampaignContact,
    CampaignMetric,
    ContactPreference,
    DialAttempt,
    OutboundCampaign,
    SuppressionEntry,
)
from apps.common.admin_base import (
    CREATED_FILTER,
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    BaseTabularInline,
    ReadOnlyInlineMixin,
    date_range,
    dropdown,
    status_badge,
)


class CampaignAudienceInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = CampaignAudience
    fields = ("name", "status", "total_contacts", "invalid_contacts", "created_at")
    readonly_fields = fields
    tab = True


class CampaignContactInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = CampaignContact
    fields = (
        "phone_number",
        "status",
        "attempt_count",
        "last_attempt_at",
        "finished_reason",
    )
    readonly_fields = fields
    ordering = ("-priority", "created_at")
    tab = True
    per_page = 25


class CampaignMetricInline(ReadOnlyInlineMixin, BaseTabularInline):
    model = CampaignMetric
    fields = (
        "period_start",
        "period_end",
        "dialed_count",
        "connected_count",
        "completed_count",
        "failed_count",
        "abandoned_count",
        "opted_out_count",
    )
    readonly_fields = fields
    ordering = ("-period_start",)
    show_change_link = False
    tab = True
    per_page = 20


@admin.register(OutboundCampaign)
class OutboundCampaignAdmin(BaseAdmin):
    list_display = (
        "campaign_header",
        "organisation",
        "status_label",
        "scheduled_start",
        "max_concurrent_calls",
        "created_at",
    )
    list_filter = (dropdown("status"), ORG_FILTER, date_range("scheduled_start"))
    list_select_related = ("organisation",)
    search_fields = ("name", "organisation__slug", "id")
    readonly_fields = (
        *TIMESTAMPS,
        "approved_by",
        "approved_at",
        "run_started_at",
        "run_finished_at",
        "cancelled_at",
    )
    autocomplete_fields = ("organisation",)
    raw_id_fields = ("contact_centre", "channel_connection", "voice_agent")
    fieldsets = (
        (
            "Campaign",
            {
                "classes": ["tab"],
                "fields": (
                    "organisation",
                    "name",
                    "description",
                    "status",
                    "contact_centre",
                    "channel_connection",
                    "voice_agent",
                ),
            },
        ),
        (
            "Schedule & pacing",
            {
                "classes": ["tab"],
                "fields": (
                    "scheduled_start",
                    "scheduled_end",
                    "contact_hours_start",
                    "contact_hours_end",
                    "max_calls_per_minute",
                    "max_concurrent_calls",
                    "attempt_cap",
                    "retry_after_seconds",
                ),
            },
        ),
        (
            "Lifecycle",
            {
                "classes": ["tab"],
                "fields": (
                    "approved_by",
                    "approved_at",
                    "run_started_at",
                    "run_finished_at",
                    "pause_reason",
                    "cancelled_at",
                    *TIMESTAMPS,
                ),
            },
        ),
    )
    inlines = (CampaignAudienceInline, CampaignContactInline, CampaignMetricInline)

    status_label = status_badge("status")

    @display(description="Campaign", header=True, ordering="name")
    def campaign_header(self, obj):
        return obj.name, (obj.description or "")[:60]


@admin.register(CampaignContact)
class CampaignContactAdmin(BaseAdmin):
    list_display = (
        "phone_number",
        "campaign",
        "status_label",
        "attempt_count",
        "last_attempt_at",
        "finished_reason",
    )
    list_filter = (dropdown("status"), ORG_FILTER, date_range("last_attempt_at"))
    list_select_related = ("campaign",)
    search_fields = ("phone_number", "campaign__name", "finished_reason")
    readonly_fields = TIMESTAMPS
    raw_id_fields = ("organisation", "campaign", "audience", "customer")

    status_label = status_badge("status")


@admin.register(DialAttempt)
class DialAttemptAdmin(BaseAdmin):
    list_display = (
        "id",
        "organisation",
        "campaign",
        "status_label",
        "attempt_number",
        "error_code",
        "created_at",
    )
    list_filter = (dropdown("status"), ORG_FILTER, CREATED_FILTER)
    list_select_related = ("organisation", "campaign")
    search_fields = (
        "id",
        "provider_call_id",
        "organisation__slug",
        "campaign__name",
    )
    readonly_fields = TIMESTAMPS
    raw_id_fields = (
        "organisation",
        "campaign",
        "campaign_contact",
        "callback_request",
        "interaction",
    )

    status_label = status_badge("status")


@admin.register(CallbackRequest)
class CallbackRequestAdmin(BaseAdmin):
    list_display = (
        "phone_number",
        "organisation",
        "status_label",
        "preferred_at",
        "attempt_count",
        "created_at",
    )
    list_filter = (dropdown("status"), ORG_FILTER, date_range("preferred_at"))
    list_select_related = ("organisation",)
    search_fields = ("phone_number", "callback_reason", "organisation__slug")
    readonly_fields = TIMESTAMPS
    raw_id_fields = (
        "organisation",
        "interaction",
        "contact_centre",
        "channel_connection",
        "queue",
        "voice_agent",
        "requested_by",
    )

    status_label = status_badge("status")


@admin.register(SuppressionEntry)
class SuppressionEntryAdmin(BaseAdmin):
    list_display = (
        "phone_number",
        "organisation",
        "reason",
        "source",
        "is_active",
        "expires_at",
    )
    list_filter = ("is_active", "source", ORG_FILTER)
    list_select_related = ("organisation",)
    search_fields = ("phone_number", "reason", "organisation__slug")
    readonly_fields = TIMESTAMPS
    raw_id_fields = ("organisation", "customer")


@admin.register(ContactPreference)
class ContactPreferenceAdmin(BaseAdmin):
    list_display = (
        "phone_number",
        "organisation",
        "allow_calls",
        "opt_out_source",
        "opt_out_at",
    )
    list_filter = ("allow_calls", ORG_FILTER)
    list_select_related = ("organisation",)
    search_fields = ("phone_number", "organisation__slug")
    readonly_fields = TIMESTAMPS
    raw_id_fields = ("organisation", "customer")
