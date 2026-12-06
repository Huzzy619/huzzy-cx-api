"""Agent queue membership.

Durable agent profiles live in ``apps.workforce``. This app keeps the
queue-assignment link and real-time presence (Redis).
"""

from typing import TYPE_CHECKING
from uuid import UUID

from django.db import models

from apps.common.models import BaseModel
from apps.contact_centres.models import Queue
from apps.organisations.models import Organisation
from apps.workforce.models import AgentProfile


class AgentQueueMembership(BaseModel):
    if TYPE_CHECKING:
        agent_id: UUID
        queue_id: UUID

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

    class Meta(BaseModel.Meta):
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


class WorkspaceClientSession(BaseModel):
    """One desk or supervisor browser connected to the workspace socket."""

    class ClientType(models.TextChoices):
        AGENT_DESKTOP = "agent_desktop", "Agent desktop"
        SUPERVISOR_CONSOLE = "supervisor_console", "Supervisor console"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="workspace_sessions",
    )
    user = models.ForeignKey(
        "identity.User",
        on_delete=models.CASCADE,
        related_name="workspace_sessions",
    )
    connection_id = models.CharField(max_length=128)
    client_type = models.CharField(max_length=32, choices=ClientType.choices)
    disconnected_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "connection_id"],
                name="ws_client_org_conn_idx",
            ),
        ]


class SupervisorIntervention(BaseModel):
    """A supervisor in a live room: Monitor, Whisper, Barge or Take over (S26).

    One row per intervention. Mode changes happen in place and are appended to
    ``mode_history``; ``ended_at`` closes it (by the supervisor, the call ending
    or the orphan sweep).
    """

    class Mode(models.TextChoices):
        MONITOR = "monitor", "Monitor"
        WHISPER = "whisper", "Whisper"
        BARGE = "barge", "Barge"
        TAKEOVER = "takeover", "Take over"

    if TYPE_CHECKING:
        organisation_id: UUID
        interaction_id: UUID
        supervisor_id: UUID

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="supervisor_interventions",
    )
    interaction = models.ForeignKey(
        "interactions.Interaction",
        on_delete=models.CASCADE,
        related_name="supervisor_interventions",
    )
    supervisor = models.ForeignKey(
        "identity.User",
        on_delete=models.CASCADE,
        related_name="supervisor_interventions",
    )
    action = models.CharField(max_length=32, default="listen")
    # Nullable / db_default so rows written by older code stay valid.
    mode = models.CharField(
        max_length=16, choices=Mode.choices, default=Mode.MONITOR, db_default="monitor"
    )
    # [{"mode": "...", "at": iso8601}], oldest first.
    mode_history = models.JSONField(default=list, null=True, blank=True)
    room_name = models.CharField(max_length=255, blank=True, db_default="")
    identity = models.CharField(max_length=128, blank=True, db_default="")
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_reason = models.CharField(max_length=32, blank=True, db_default="")


class DeskPreference(BaseModel):
    """Per-user desk preferences (S21 · TOK-40/41). One row per user."""

    class Density(models.TextChoices):
        COMFORTABLE = "comfortable", "Comfortable"
        COMPACT = "compact", "Compact"

    user = models.OneToOneField(
        "identity.User",
        on_delete=models.CASCADE,
        related_name="desk_preference",
    )
    # Blank = follow the channel default (Compact for WhatsApp, else Comfortable).
    density = models.CharField(max_length=16, choices=Density.choices, blank=True)
