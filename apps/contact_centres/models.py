"""Contact centre, queue and channel connection models."""

from typing import TYPE_CHECKING
from uuid import UUID

from django.db import models

from apps.common.models import BaseModel
from apps.organisations.models import Organisation

if TYPE_CHECKING:
    from django.db.models.manager import RelatedManager


class ContactCentre(BaseModel):
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        related_name="contact_centres",
    )
    name = models.CharField(max_length=150)
    timezone = models.CharField(max_length=64, default="Africa/Lagos")
    is_active = models.BooleanField(default=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "name"],
                name="uniq_contact_centre_name_per_org",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Queue(BaseModel):
    if TYPE_CHECKING:
        contact_centre_id: UUID
        requirements: RelatedManager[QueueRequirement]
        organisation_id: UUID

    class RoutingStrategy(models.TextChoices):
        ROUND_ROBIN = "round_robin", "Round robin"
        LONGEST_IDLE = "longest_idle", "Longest idle"

    class OverflowAction(models.TextChoices):
        CALLBACK = "callback", "Callback"
        TICKET = "ticket", "Ticket"
        TERMINATE = "terminate", "Terminate"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        related_name="queues",
    )
    contact_centre = models.ForeignKey(
        ContactCentre,
        on_delete=models.PROTECT,
        related_name="queues",
    )
    name = models.CharField(max_length=150)
    routing_strategy = models.CharField(
        max_length=20,
        choices=RoutingStrategy.choices,
        default=RoutingStrategy.ROUND_ROBIN,
    )
    overflow_queue = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="overflow_sources",
    )
    max_wait_seconds = models.PositiveIntegerField(default=60)
    overflow_action = models.CharField(
        max_length=20,
        choices=OverflowAction.choices,
        default=OverflowAction.TERMINATE,
    )
    # Empty means the queue is open. Keys are mon..sun, values are [start, end].
    business_hours = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "name"],
                name="uniq_queue_name_per_org",
            ),
            # A queue cannot overflow to itself.
            models.CheckConstraint(
                condition=~models.Q(overflow_queue=models.F("id")),
                name="queue_no_self_overflow",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "is_active"],
                name="queue_org_active_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class QueueRequirement(BaseModel):
    if TYPE_CHECKING:
        queue_id: UUID
        skill_id: UUID

    """Optional skill gate. A queue with no rows accepts any member."""

    queue = models.ForeignKey(
        Queue,
        on_delete=models.CASCADE,
        related_name="requirements",
    )
    skill = models.ForeignKey(
        "workforce.AgentSkill",
        on_delete=models.CASCADE,
        related_name="queue_requirements",
    )
    min_proficiency = models.PositiveSmallIntegerField(default=1)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["queue", "skill"],
                name="uniq_queue_skill_req",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.queue_id}:{self.skill_id}"


class ChannelConnection(BaseModel):
    if TYPE_CHECKING:
        contact_centre_id: UUID

    class Channel(models.TextChoices):
        VOICE = "voice", "Voice"
        WHATSAPP = "whatsapp", "WhatsApp"
        WEBCHAT = "webchat", "Web chat"
        INSTAGRAM = "instagram", "Instagram"
        DISCORD = "discord", "Discord"
        TIKTOK = "tiktok", "TikTok"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        DISABLED = "disabled", "Disabled"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        related_name="channel_connections",
    )
    contact_centre = models.ForeignKey(
        ContactCentre,
        on_delete=models.PROTECT,
        related_name="channel_connections",
    )
    channel = models.CharField(max_length=20, choices=Channel.choices)
    provider = models.CharField(max_length=80)
    provider_account_id = models.CharField(max_length=200)
    inbound_number = models.CharField(max_length=32)
    # Points at a secret manager entry. Never store the raw provider secret.
    credential_reference = models.CharField(max_length=255)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.ACTIVE
    )

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "provider_account_id", "inbound_number"],
                name="uniq_provider_inbound_number",
            ),
        ]
        indexes = [
            models.Index(
                fields=["provider", "provider_account_id"],
                name="channel_provider_account_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.provider}:{self.inbound_number}"

    @property
    def is_active(self) -> bool:
        return self.status == self.Status.ACTIVE
