from django.contrib import admin
from django.shortcuts import redirect
from django.urls import reverse
from unfold.decorators import action

from apps.common.admin_base import (
    ORG_FILTER,
    TIMESTAMPS,
    BaseAdmin,
    BaseTabularInline,
    dropdown,
    status_badge,
)
from apps.telephony.models import InboundDid, SipTrunk, WhatsAppVoiceConnection


class InboundDidInline(BaseTabularInline):
    model = InboundDid
    fields = ("e164", "status", "voice_agent_version", "channel_connection")
    raw_id_fields = ("voice_agent_version", "channel_connection")
    tab = True
    per_page = 20


@admin.register(SipTrunk)
class SipTrunkAdmin(BaseAdmin):
    list_display = (
        "name",
        "organisation",
        "provider",
        "status_label",
        "connection_status",
        "livekit_trunk_id",
        "twilio_trunk_sid",
    )
    list_filter = (dropdown("status"), "provider", ORG_FILTER)
    list_select_related = ("organisation",)
    search_fields = (
        "name",
        "livekit_trunk_id",
        "twilio_trunk_sid",
        "organisation__slug",
    )
    readonly_fields = (*TIMESTAMPS, "connection_status", "last_error")
    autocomplete_fields = ("organisation",)
    raw_id_fields = ("contact_centre",)
    exclude = ("auth_token_vault_ref",)
    fieldsets = (
        (
            "Trunk",
            {
                "classes": ["tab"],
                "fields": (
                    "organisation",
                    "contact_centre",
                    "name",
                    "provider",
                    "status",
                    "connection_status",
                    "last_error",
                ),
            },
        ),
        (
            "LiveKit",
            {
                "classes": ["tab"],
                "fields": (
                    "livekit_trunk_id",
                    "livekit_outbound_trunk_id",
                    "livekit_dispatch_rule_id",
                    "allowed_addresses",
                    "auth_username",
                ),
            },
        ),
        (
            "Twilio",
            {
                "classes": ["tab"],
                "fields": (
                    "twilio_account_sid",
                    "twilio_trunk_sid",
                    "twilio_termination_uri",
                ),
            },
        ),
        ("System", {"classes": ["tab"], "fields": TIMESTAMPS}),
    )
    inlines = (InboundDidInline,)
    actions_detail = ("open_telephony_ops",)

    status_label = status_badge("status")

    @action(description="Open in Telephony Ops", icon="settings_phone", url_path="ops")
    def open_telephony_ops(self, request, object_id):
        return redirect(reverse("dcr_telephony_ops:trunk_detail", args=[object_id]))


@admin.register(InboundDid)
class InboundDidAdmin(BaseAdmin):
    list_display = (
        "e164",
        "organisation",
        "trunk",
        "voice_agent_version",
        "status_label",
    )
    list_filter = (dropdown("status"), ORG_FILTER)
    list_select_related = ("organisation", "trunk", "voice_agent_version")
    search_fields = ("e164", "organisation__slug")
    readonly_fields = TIMESTAMPS
    autocomplete_fields = ("organisation", "trunk")
    raw_id_fields = ("voice_agent_version", "channel_connection")

    status_label = status_badge("status")


@admin.register(WhatsAppVoiceConnection)
class WhatsAppVoiceConnectionAdmin(BaseAdmin):
    list_display = (
        "name",
        "organisation",
        "whatsapp_phone_number_id",
        "display_e164",
        "status_label",
    )
    list_filter = (dropdown("status"), ORG_FILTER)
    list_select_related = ("organisation",)
    search_fields = ("name", "whatsapp_phone_number_id", "display_e164")
    readonly_fields = (*TIMESTAMPS, "last_error")
    autocomplete_fields = ("organisation",)
    raw_id_fields = ("contact_centre", "channel_connection")
    exclude = ("access_token_vault_ref", "webhook_verify_token")

    status_label = status_badge("status")
