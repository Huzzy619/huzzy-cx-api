"""Workforce teams, agent profiles and skill assignments."""

from typing import TYPE_CHECKING
from uuid import UUID

from django.db import models

from apps.common.models import BaseModel
from apps.identity.models import OrganisationMembership, User
from apps.organisations.models import Organisation


class Team(BaseModel):
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="teams",
        db_index=True,
    )
    name = models.CharField(max_length=100)
    lead = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="led_teams",
    )
    description = models.TextField(blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "name"],
                name="unique_org_team_name",
            )
        ]

    def __str__(self) -> str:
        return self.name


class AgentProfile(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID

        membership_id: UUID

    class DeliveryChannel(models.TextChoices):
        WEBRTC = "webrtc", "WebRTC Softphone (Browser)"
        SIP_DEVICE = "sip_device", "Hardware SIP Deskphone"
        PSTN_FORWARD = "pstn_forward", "PSTN Mobile Forwarding"
        MOBILE_APP = "mobile_app", "Kora mobile app"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        DISABLED = "disabled", "Disabled"

    membership = models.OneToOneField(
        OrganisationMembership,
        on_delete=models.CASCADE,
        related_name="agent_profile",
    )
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="agent_profiles",
        db_index=True,
    )
    team = models.ForeignKey(
        Team,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="agents",
    )
    preferred_delivery = models.CharField(
        max_length=20,
        choices=DeliveryChannel.choices,
        default=DeliveryChannel.WEBRTC,
    )
    sip_extension = models.CharField(max_length=32, blank=True, null=True)
    pstn_backup_number = models.CharField(max_length=32, blank=True, null=True)
    max_concurrent_voice = models.PositiveSmallIntegerField(default=1)
    max_concurrent_chats = models.PositiveSmallIntegerField(default=3)
    supported_languages = models.JSONField(default=list)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
        db_index=True,
    )
    metadata = models.JSONField(default=dict, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "status"],
                name="agent_org_status_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"agent:{self.membership_id}"

    @property
    def user_id(self):
        return self.membership.user_id

    @property
    def user(self):
        return self.membership.user

    @property
    def is_active(self) -> bool:
        return self.status == self.Status.ACTIVE

    @property
    def max_concurrent_voice_calls(self) -> int:
        """Alias used by presence / routing code."""

        return self.max_concurrent_voice


class AgentSkill(BaseModel):
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="skills",
        db_index=True,
    )
    name = models.CharField(max_length=50)
    description = models.CharField(max_length=255, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "name"],
                name="unique_org_skill_name",
            )
        ]

    def __str__(self) -> str:
        return self.name


class AgentActivity(BaseModel):
    """Presence history. The live lease stays in Redis."""

    class State(models.TextChoices):
        OFFLINE = "offline", "Offline"
        AVAILABLE = "available", "Available"
        RINGING = "ringing", "Ringing"
        BUSY = "busy", "Busy"
        AFTER_CALL_WORK = "after_call_work", "After call work"
        AWAY = "away", "Away"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="agent_activities",
    )
    agent = models.ForeignKey(
        AgentProfile,
        on_delete=models.CASCADE,
        related_name="activities",
    )
    state = models.CharField(max_length=20, choices=State.choices)
    reason = models.CharField(max_length=64, blank=True)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["agent", "started_at"],
                name="agent_activity_started_idx",
            ),
        ]


class AgentSkillAssignment(BaseModel):
    profile = models.ForeignKey(
        AgentProfile,
        on_delete=models.CASCADE,
        related_name="skill_assignments",
    )
    skill = models.ForeignKey(
        AgentSkill,
        on_delete=models.CASCADE,
        related_name="assignments",
    )
    proficiency = models.PositiveSmallIntegerField(default=1)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["profile", "skill"],
                name="unique_profile_skill_assignment",
            )
        ]
