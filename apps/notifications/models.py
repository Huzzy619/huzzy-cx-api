"""Inbox, rules, and provider dispatch records.

Desk offer rings stay on the workspace socket. These rows are the durable
toast inbox and the offline SMS and email cascade.
"""

from typing import TYPE_CHECKING
from uuid import UUID

from django.db import models

from apps.common.models import BaseModel


class NotificationRule(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID

    class Severity(models.TextChoices):
        LOW = "low", "Low"
        NORMAL = "normal", "Normal"
        HIGH = "high", "High"
        URGENT = "urgent", "Urgent"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="notification_rules",
    )
    event_type = models.CharField(max_length=100)
    severity = models.CharField(
        max_length=16,
        choices=Severity.choices,
        default=Severity.NORMAL,
    )
    channels = models.JSONField(default=list, blank=True)
    recipient = models.JSONField(default=dict, blank=True)
    debounce_key = models.CharField(max_length=200, default="{event_type}")
    debounce_seconds = models.PositiveIntegerField(default=5)
    cascade_if_offline = models.BooleanField(default=False)
    title_template = models.CharField(max_length=255)
    body_template = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "is_active"],
                name="notif_rule_org_active",
            ),
        ]


class NotificationInboxItem(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID
        user_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="notification_inbox",
    )
    user = models.ForeignKey(
        "identity.User",
        on_delete=models.CASCADE,
        related_name="notification_inbox",
    )
    rule = models.ForeignKey(
        NotificationRule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inbox_items",
    )
    title = models.CharField(max_length=255)
    body = models.TextField(blank=True)
    payload = models.JSONField(default=dict, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["user", "read_at", "created_at"],
                name="notif_inbox_user_idx",
            ),
        ]


class NotificationDispatch(BaseModel):
    class Channel(models.TextChoices):
        SMS = "sms", "SMS"
        EMAIL = "email", "Email"
        PUSH = "push", "Push"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SENT = "sent", "Sent"
        SKIPPED = "skipped", "Skipped"
        FAILED = "failed", "Failed"

    inbox_item = models.ForeignKey(
        NotificationInboxItem,
        on_delete=models.CASCADE,
        related_name="dispatches",
    )
    channel = models.CharField(max_length=16, choices=Channel.choices)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
    )
    provider = models.CharField(max_length=40, blank=True)
    provider_message_id = models.CharField(max_length=120, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["inbox_item", "channel"],
                name="uniq_notif_dispatch",
            ),
        ]


class MessageLog(BaseModel):
    """One transactional message on one channel.

    Rendered bodies and template context are never stored: they can carry
    one-time codes and reset links.
    """

    class Channel(models.TextChoices):
        EMAIL = "email", "Email"
        SMS = "sms", "SMS"
        WHATSAPP = "whatsapp", "WhatsApp"
        PUSH = "push", "Push"

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        SENT = "sent", "Sent"
        SKIPPED = "skipped", "Skipped"
        FAILED = "failed", "Failed"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="message_logs",
    )
    user = models.ForeignKey(
        "identity.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="message_logs",
    )
    channel = models.CharField(max_length=16, choices=Channel.choices)
    recipient = models.CharField(max_length=255)
    template = models.CharField(max_length=120, blank=True)
    subject = models.CharField(max_length=255, blank=True)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.QUEUED
    )
    provider = models.CharField(max_length=40, blank=True)
    provider_message_id = models.CharField(max_length=255, blank=True)
    error = models.TextField(blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    dedupe_key = models.CharField(max_length=200, blank=True, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["user", "template", "created_at"],
                name="message_log_user_tpl_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.channel}:{self.template}:{self.status}"


class NotificationPreference(BaseModel):
    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="notification_preferences",
    )
    user = models.ForeignKey(
        "identity.User",
        on_delete=models.CASCADE,
        related_name="notification_preferences",
    )
    sms_opt_out = models.BooleanField(default=False)
    email_opt_out = models.BooleanField(default=False)
    push_opt_out = models.BooleanField(default=False)
    # Lock-screen text: generic unless the user opts in to details (MOB-PUSH-20).
    lock_screen_details = models.BooleanField(default=False)
    # Supervisors: show a breaching queue as a Live Activity on the iPhone (M12).
    queue_live_activity = models.BooleanField(default=False)
    quiet_start = models.TimeField(null=True, blank=True)
    quiet_end = models.TimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "user"],
                name="uniq_notif_pref",
            ),
        ]


class PushDevice(BaseModel):
    """A phone that can receive push (MOB-PUSH-01). Tokens belong to the user; the
    organisation of each notification is checked at send time."""

    if TYPE_CHECKING:
        device_session_id: UUID

    class Platform(models.TextChoices):
        IOS = "ios", "iOS"
        ANDROID = "android", "Android"

    class TokenKind(models.TextChoices):
        FCM = "fcm", "FCM"
        APNS_VOIP = "apns_voip", "APNs VoIP"
        LIVE_ACTIVITY = "live_activity", "Live Activity"

    class AppEnvironment(models.TextChoices):
        DEVELOPMENT = "development", "Development"
        STAGING = "staging", "Staging"
        PRODUCTION = "production", "Production"

    user = models.ForeignKey(
        "identity.User", on_delete=models.CASCADE, related_name="push_devices"
    )
    device_session = models.ForeignKey(
        "identity.DeviceSession",
        on_delete=models.CASCADE,
        related_name="push_devices",
    )
    platform = models.CharField(max_length=10, choices=Platform.choices)
    token_kind = models.CharField(
        max_length=20, choices=TokenKind.choices, default=TokenKind.FCM
    )
    token = models.CharField(max_length=4096)
    app_environment = models.CharField(max_length=20, choices=AppEnvironment.choices)
    app_version = models.CharField(max_length=40, blank=True)
    locale = models.CharField(max_length=20, blank=True)
    enabled = models.BooleanField(default=True)
    last_registered_at = models.DateTimeField()
    last_failure_at = models.DateTimeField(null=True, blank=True)
    failure_count = models.PositiveSmallIntegerField(default=0)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["device_session", "token_kind"],
                name="uniq_push_device_kind",
            ),
        ]
        indexes = [models.Index(fields=["user", "enabled"])]


class QueueLiveActivity(BaseModel):
    """A breaching queue shown live on one iPhone's lock screen (M12, MOB-BE-34).

    The server starts it with the phone's push-to-start token when the queue
    breaches, updates it while the breach lasts and ends it when the queue
    recovers or after eight hours. Only aggregate numbers are ever sent.
    """

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        ENDED = "ended", "Ended"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="queue_live_activities",
    )
    user = models.ForeignKey(
        "identity.User", on_delete=models.CASCADE, related_name="queue_live_activities"
    )
    device = models.ForeignKey(
        PushDevice, on_delete=models.CASCADE, related_name="queue_live_activities"
    )
    queue = models.ForeignKey(
        "contact_centres.Queue",
        on_delete=models.CASCADE,
        related_name="live_activities",
    )
    # The activity's own update token, sent by the phone once the activity runs.
    update_token = models.CharField(max_length=4096, blank=True)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.ACTIVE
    )
    # The last numbers sent, so an unchanged queue costs no push.
    last_state = models.JSONField(default=dict, blank=True)
    last_pushed_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    end_reason = models.CharField(max_length=20, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["device", "queue"],
                condition=models.Q(status="active"),
                name="uniq_active_queue_activity",
            ),
        ]
