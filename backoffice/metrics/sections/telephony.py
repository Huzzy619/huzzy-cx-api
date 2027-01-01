"""Trunk and messaging figures for the backoffice dashboard."""

from django.urls import reverse

from apps.messaging.models import ConversationSession, Message, MessagingChannel
from apps.telephony.models import InboundDid, SipTrunk, WhatsAppVoiceConnection

from ..helpers import (
    breakdown,
    daily_counts,
    doughnut_chart,
    kpi,
    label_cell,
    percent,
    series_chart,
    start_of_window,
    table,
)


def build(days: int) -> dict:
    """Trunks that need attention and message delivery."""

    start = start_of_window(days)
    trunks = SipTrunk.objects.all()
    trunk_total = trunks.count()
    trunk_active = trunks.filter(status=SipTrunk.Status.ACTIVE).count()
    trunk_error = trunks.filter(status=SipTrunk.Status.ERROR).count()

    messages = Message.objects.filter(created_at__gte=start)
    message_total = messages.count()
    message_failed = messages.filter(status=Message.Status.FAILED).count()

    channels = MessagingChannel.objects.all()

    kpis = [
        kpi(
            "SIP trunks active",
            f"{trunk_active}/{trunk_total}",
            icon="settings_phone",
            footer=f"{trunk_error} in error",
            href=reverse("dcr_telephony_ops:index"),
            variant="danger" if trunk_error else "",
        ),
        kpi(
            "Inbound DIDs",
            InboundDid.objects.filter(status=InboundDid.Status.ACTIVE).count(),
            icon="dialpad",
            footer=f"{InboundDid.objects.count()} provisioned",
            href=reverse("admin:telephony_inbounddid_changelist"),
        ),
        kpi(
            "WhatsApp voice",
            WhatsAppVoiceConnection.objects.filter(
                status=WhatsAppVoiceConnection.Status.ACTIVE
            ).count(),
            icon="phone_in_talk",
            footer=(
                f"{WhatsAppVoiceConnection.objects.filter(status=WhatsAppVoiceConnection.Status.ERROR).count()}"
                " in error"
            ),
            href=reverse("admin:telephony_whatsappvoiceconnection_changelist"),
        ),
        kpi(
            "Messaging channels",
            channels.filter(status=MessagingChannel.Status.ACTIVE).count(),
            icon="chat",
            footer=f"{channels.count()} configured",
            href=reverse("admin:messaging_messagingchannel_changelist"),
        ),
        kpi(
            "Messages",
            message_total,
            icon="sms",
            footer=f"{percent(message_failed, message_total)} failed",
            href=reverse("admin:messaging_message_changelist"),
            variant="warning" if message_failed else "",
        ),
        kpi(
            "Conversations",
            ConversationSession.objects.filter(created_at__gte=start).count(),
            icon="chat_bubble",
            footer=f"Opened in the last {days} days",
        ),
    ]

    message_status = breakdown(messages, "status")

    problem_trunks = list(
        trunks.exclude(status=SipTrunk.Status.ACTIVE)
        .select_related("organisation")
        .order_by("-updated_at")[:10]
    )

    panels = [
        {
            "kind": "line",
            "title": "Messages per day",
            "subtitle": "Inbound vs outbound",
            "chart": series_chart(
                daily_counts(
                    Message.objects.all(), "created_at", days, split_by="direction"
                ),
                days,
            ),
            "wide": True,
        },
        {
            "kind": "doughnut",
            "title": "Message delivery status",
            "chart": doughnut_chart(message_status),
            "items": message_status,
        },
        {
            "kind": "breakdown",
            "title": "SIP trunk status",
            "items": breakdown(trunks, "status"),
        },
        {
            "kind": "breakdown",
            "title": "Messaging channels by type",
            "items": breakdown(channels, "channel_type"),
        },
        {
            "kind": "breakdown",
            "title": "Messaging channel status",
            "items": breakdown(channels, "status"),
        },
        {
            "kind": "table",
            "title": "Trunks needing attention",
            "table": table(
                ["Trunk", "Organisation", "Status", "Connection", "Last error"],
                [
                    [
                        trunk.name,
                        trunk.organisation.slug,
                        label_cell(trunk.status),
                        trunk.connection_status or "—",
                        (trunk.last_error or "—")[:80],
                    ]
                    for trunk in problem_trunks
                ],
                links=[
                    reverse("dcr_telephony_ops:trunk_detail", args=[trunk.id])
                    for trunk in problem_trunks
                ],
            ),
            "wide": True,
        },
    ]

    return {"kpis": kpis, "panels": panels}
