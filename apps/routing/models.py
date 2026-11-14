"""Immutable log of one handoff decision."""

from __future__ import annotations

from django.db import models

from apps.common.models import TimestampedModel, UUIDModel


class RoutingAttempt(UUIDModel, TimestampedModel):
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

    class Meta:
        indexes = [
            models.Index(
                fields=["interaction", "created_at"],
                name="routing_att_inter_idx",
            ),
        ]
