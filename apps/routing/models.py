"""Immutable log of one handoff decision."""

from typing import TYPE_CHECKING
from uuid import UUID

from django.db import models

from apps.common.models import BaseModel


class RoutingAttempt(BaseModel):
    class Outcome(models.TextChoices):
        RESERVED = "reserved", "Reserved"
        REJECTED = "rejected", "Rejected"
        TIMED_OUT = "timed_out", "Timed out"
        OVERFLOWED = "overflowed", "Overflowed"
        CONNECTED = "connected", "Connected"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="routing_attempts",
    )
    interaction = models.ForeignKey(
        "interactions.Interaction",
        on_delete=models.CASCADE,
        related_name="routing_attempts",
    )
    queue = models.ForeignKey(
        "contact_centres.Queue",
        on_delete=models.CASCADE,
        related_name="routing_attempts",
    )
    selected_agent = models.ForeignKey(
        "workforce.AgentProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="routing_attempts",
    )
    outcome = models.CharField(max_length=20, choices=Outcome.choices)
    candidate_ranking = models.JSONField(default=list, blank=True)
    evaluation_latency_ms = models.FloatField(default=0)
    correlation_id = models.UUIDField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["interaction", "created_at"],
                name="routing_att_inter_idx",
            ),
        ]


class RingAttempt(BaseModel):
    """One phone rung for one voice offer (MOB-CALL-02, M08).

    Measures ring delivery per device: when we sent it, when the phone showed the
    call, and how it ended. Holds ids and timings only, no customer data.
    """

    if TYPE_CHECKING:
        organisation_id: UUID
        assignment_id: UUID
        device_session_id: UUID

    class Transport(models.TextChoices):
        VOIP = "voip", "APNs VoIP"
        FCM = "fcm", "FCM data"
        ALERT = "alert", "Notification (no call UI)"

    class Outcome(models.TextChoices):
        RINGING = "ringing", "Ringing"
        ANSWERED = "answered", "Answered"
        DECLINED = "declined", "Declined"
        ANSWERED_ELSEWHERE = "answered_elsewhere", "Answered elsewhere"
        EXPIRED = "expired", "Expired"
        CANCELLED = "cancelled", "Cancelled"
        UNREACHABLE = "unreachable", "Unreachable"
        FAILED = "failed", "Send failed"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="ring_attempts",
    )
    assignment = models.ForeignKey(
        "interactions.InteractionAssignment",
        on_delete=models.CASCADE,
        related_name="ring_attempts",
    )
    device_session = models.ForeignKey(
        "identity.DeviceSession",
        on_delete=models.CASCADE,
        related_name="ring_attempts",
    )
    platform = models.CharField(max_length=10)
    transport = models.CharField(max_length=10, choices=Transport.choices)
    app_version = models.CharField(max_length=32, blank=True)
    sent_at = models.DateTimeField()
    delivered_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    outcome = models.CharField(
        max_length=20, choices=Outcome.choices, default=Outcome.RINGING
    )

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(fields=["assignment"], name="ring_att_assignment_idx"),
            models.Index(
                fields=["organisation", "sent_at"], name="ring_att_org_sent_idx"
            ),
        ]

    @property
    def latency_ms(self) -> int | None:
        if self.delivered_at is None:
            return None
        return int((self.delivered_at - self.sent_at).total_seconds() * 1000)
