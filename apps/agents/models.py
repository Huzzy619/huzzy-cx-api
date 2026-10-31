"""Agent queue membership.

Durable agent profiles live in ``apps.workforce``. This app keeps the
queue-assignment link and real-time presence (Redis).
"""

from __future__ import annotations

from django.db import models

from apps.common.models import TimestampedModel, UUIDModel
from apps.contact_centres.models import Queue
from apps.organisations.models import Organisation
from apps.workforce.models import AgentProfile


class AgentQueueMembership(UUIDModel, TimestampedModel):
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        related_name="agent_queue_memberships",
    )
    agent = models.ForeignKey(
        AgentProfile,
        on_delete=models.CASCADE,
        related_name="queue_memberships",
    )
    queue = models.ForeignKey(
        Queue,
        on_delete=models.CASCADE,
        related_name="agent_memberships",
    )
    priority = models.PositiveSmallIntegerField(default=100)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["agent", "queue"],
                name="uniq_agent_queue",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "queue", "agent"],
                name="agentqueue_org_queue_agent_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.agent_id}->{self.queue_id}"
