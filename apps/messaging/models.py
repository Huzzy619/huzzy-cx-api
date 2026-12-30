"""Messaging channels, 24h sessions, and normalized messages."""

from typing import TYPE_CHECKING
from uuid import UUID

from django.db import models
from django.utils import timezone

from apps.common.models import BaseModel

if TYPE_CHECKING:
    pass


class MessagingChannel(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID
        contact_centre_id: UUID
        channel_connection_id: UUID | None
        workflow_definition_id: UUID | None
        voice_agent_id: UUID | None

    class ChannelType(models.TextChoices):
        WHATSAPP = "whatsapp", "WhatsApp"
        INSTAGRAM = "instagram", "Instagram"
        DISCORD = "discord", "Discord"
        TIKTOK = "tiktok", "TikTok"
        WEBCHAT = "webchat", "Web chat"
        CUSTOM = "custom", "Custom"

    class ProviderType(models.TextChoices):
        META_CLOUD = "meta_cloud", "Meta Cloud API"
        GENERIC_WEBHOOK = "generic_webhook", "Generic webhook"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACTIVE = "active", "Active"
        DISABLED = "disabled", "Disabled"
        ERROR = "error", "Error"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="messaging_channels",
    )
    contact_centre = models.ForeignKey(
        "contact_centres.ContactCentre",
        on_delete=models.PROTECT,
        related_name="messaging_channels",
    )
    name = models.CharField(max_length=120)
    channel_type = models.CharField(max_length=20, choices=ChannelType.choices)
    provider_type = models.CharField(max_length=32, choices=ProviderType.choices)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    # Meta WhatsApp / IG
    phone_number_id = models.CharField(max_length=64, blank=True)
    waba_id = models.CharField(max_length=64, blank=True)
    display_address = models.CharField(max_length=64, blank=True)
    # Generic webhook
    outbound_url = models.URLField(max_length=512, blank=True)
    inbound_path_map = models.JSONField(default=dict, blank=True)
    webhook_verify_token = models.CharField(max_length=128, blank=True)
    access_token_vault_ref = models.CharField(max_length=255, blank=True)
    signing_secret_vault_ref = models.CharField(max_length=255, blank=True)
    channel_connection = models.ForeignKey(
        "contact_centres.ChannelConnection",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="messaging_channels",
    )
    # The agent that answers messages, always by its published version. Unset: the
    # contact centre's active agent, as on calls.
    voice_agent = models.ForeignKey(
        "voice_agents.VoiceAgent",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="messaging_channels",
    )
    # Optional workflow. It wins over the agent.
    workflow_definition = models.ForeignKey(
        "workflows.WorkflowDefinition",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="messaging_channels",
    )
    last_error = models.TextField(blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "name"],
                name="uniq_messaging_channel_name",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "status"],
                name="msg_channel_org_status_idx",
            ),
            models.Index(
                fields=["provider_type", "phone_number_id"],
                name="msg_channel_provider_phone_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.channel_type}:{self.name}"


class ConversationSession(BaseModel):
    """Customer-service window (24h for Meta WhatsApp)."""

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="conversation_sessions",
    )
    channel = models.ForeignKey(
        MessagingChannel,
        on_delete=models.PROTECT,
        related_name="sessions",
    )
    interaction = models.ForeignKey(
        "interactions.Interaction",
        on_delete=models.PROTECT,
        related_name="conversation_sessions",
    )
    customer_key = models.CharField(max_length=128)
    window_started_at = models.DateTimeField()
    window_expires_at = models.DateTimeField()
    last_customer_message_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["channel", "customer_key", "-window_expires_at"],
                name="msg_session_customer_idx",
            ),
        ]

    @property
    def is_open(self) -> bool:
        return self.window_expires_at >= timezone.now()


class Message(BaseModel):
    if TYPE_CHECKING:
        interaction_id: UUID
        organisation_id: UUID

    class Direction(models.TextChoices):
        INBOUND = "inbound", "Inbound"
        OUTBOUND = "outbound", "Outbound"

    class Status(models.TextChoices):
        RECEIVED = "received", "Received"
        QUEUED = "queued", "Queued"
        SENT = "sent", "Sent"
        DELIVERED = "delivered", "Delivered"
        READ = "read", "Read"
        FAILED = "failed", "Failed"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="messages",
    )
    interaction = models.ForeignKey(
        "interactions.Interaction",
        on_delete=models.PROTECT,
        related_name="messages",
    )
    channel = models.ForeignKey(
        MessagingChannel,
        on_delete=models.PROTECT,
        related_name="messages",
    )
    direction = models.CharField(max_length=16, choices=Direction.choices)
    provider_message_id = models.CharField(max_length=128, blank=True)
    body = models.TextField(blank=True)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.RECEIVED
    )
    idempotency_key = models.CharField(max_length=128, blank=True)
    raw = models.JSONField(default=dict, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "provider_message_id"],
                condition=~models.Q(provider_message_id=""),
                name="uniq_msg_provider_message_id",
            ),
            models.UniqueConstraint(
                fields=["organisation", "idempotency_key"],
                condition=~models.Q(idempotency_key=""),
                name="uniq_msg_idempotency",
            ),
        ]
        indexes = [
            models.Index(
                fields=["interaction", "created_at"],
                name="msg_interaction_created_idx",
            ),
        ]


class TextAgentTurn(BaseModel):
    """One answer by the AI agent to one or more customer messages.

    Kept so that a retried turn carries on from the tools it already used and
    sends the reply it already wrote, instead of doing either twice.
    """

    if TYPE_CHECKING:
        organisation_id: UUID
        interaction_id: UUID
        voice_session_id: UUID | None

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        ANSWERED = "answered", "Answered"
        FAILED = "failed", "Failed"

    class Action(models.TextChoices):
        REPLIED = "replied", "Replied"
        ENDED = "ended", "Said goodbye"
        WITH_PEOPLE = "with_people", "Passed to people"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="text_agent_turns",
    )
    interaction = models.ForeignKey(
        "interactions.Interaction",
        on_delete=models.CASCADE,
        related_name="text_agent_turns",
    )
    voice_session = models.ForeignKey(
        "voice_agents.VoiceSession",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="text_agent_turns",
    )
    # The last message that started this turn; the same on every retry.
    turn_key = models.CharField(max_length=64)
    message_ids = models.JSONField(default=list, blank=True)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.RUNNING
    )
    action = models.CharField(
        max_length=16, choices=Action.choices, default=Action.REPLIED
    )
    claimed_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    # Tool calls and results, as the model saw them. Cleared when the
    # conversation closes; VoiceToolInvocation keeps the audit record.
    tool_rows = models.JSONField(default=list, blank=True)
    reply = models.TextField(blank=True)
    # What came before the messages the model still reads word for word.
    summary = models.TextField(blank=True)
    summarised_to = models.DateTimeField(null=True, blank=True)
    model = models.CharField(max_length=120, blank=True)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    credits = models.PositiveIntegerField(default=0)
    # The part of ``credits`` past the plan's allowance, taken from the balance.
    credits_charged = models.PositiveIntegerField(default=0)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["interaction", "turn_key"], name="uniq_text_turn_key"
            ),
        ]
        indexes = [
            models.Index(
                fields=["interaction", "created_at"], name="text_turn_interaction_idx"
            ),
        ]


class MessageAsset(BaseModel):
    if TYPE_CHECKING:
        message_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="message_assets",
    )
    message = models.ForeignKey(
        Message,
        on_delete=models.CASCADE,
        related_name="assets",
    )
    object_key = models.CharField(max_length=512)
    mime_type = models.CharField(max_length=128, blank=True)
    size_bytes = models.PositiveIntegerField(default=0)
    provider_media_id = models.CharField(max_length=128, blank=True)


class MessageTemplate(BaseModel):
    if TYPE_CHECKING:
        channel_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="message_templates",
    )
    channel = models.ForeignKey(
        MessagingChannel,
        on_delete=models.CASCADE,
        related_name="templates",
    )
    name = models.CharField(max_length=128)
    locale = models.CharField(max_length=16, default="en")
    components = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=32, default="approved")

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["channel", "name", "locale"],
                name="uniq_msg_template_name_locale",
            ),
        ]
