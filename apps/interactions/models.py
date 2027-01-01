"""Interaction lifecycle models.

``interactions`` owns interaction lifecycle rules. The canonical status set is
independent of any provider's event names so provider-specific events can be
translated into a stable state machine (see ``apps.interactions.state``).
"""

import uuid
from typing import TYPE_CHECKING, Any
from uuid import UUID

from django.conf import settings
from django.db import models

from apps.common.models import BaseModel, UUIDModel
from apps.organisations.models import Organisation

if TYPE_CHECKING:
    from django.db.models.manager import RelatedManager

    pass


class Interaction(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID
        customer_id: UUID | None
        contact_centre_id: UUID
        channel_connection_id: UUID | None
        queue_id: UUID | None
        assigned_agent_id: UUID | None
        assigned_user_id: UUID | None
        assignments: RelatedManager[InteractionAssignment]

    class Channel(models.TextChoices):
        VOICE = "voice", "Voice"
        WHATSAPP = "whatsapp", "WhatsApp"
        WEBCHAT = "webchat", "Web chat"
        INSTAGRAM = "instagram", "Instagram"
        DISCORD = "discord", "Discord"
        TIKTOK = "tiktok", "TikTok"

    class Direction(models.TextChoices):
        INBOUND = "inbound", "Inbound"
        OUTBOUND = "outbound", "Outbound"

    class Status(models.TextChoices):
        INITIATED = "initiated", "Initiated"
        CREATED = "created", "Created"
        QUEUED = "queued", "Queued"
        ROUTING = "routing", "Routing"
        RINGING = "ringing", "Ringing"
        IN_PROGRESS = "in_progress", "In progress"
        ACTIVE = "active", "Active"
        ON_HOLD = "on_hold", "On hold"
        TRANSFERRING = "transferring", "Transferring"
        ENDED = "ended", "Ended"
        WRAP_UP = "wrap_up", "Wrap up"
        PROCESSING = "processing", "Processing"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
        ABANDONED = "abandoned", "Abandoned"

    class AIEnrichmentStatus(models.TextChoices):
        NOT_APPLICABLE = "not_applicable", "Not applicable"
        PENDING = "pending", "Pending"
        IN_PROGRESS = "in_progress", "In progress"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        related_name="interactions",
    )
    contact_centre = models.ForeignKey(
        "contact_centres.ContactCentre",
        on_delete=models.PROTECT,
        related_name="interactions",
        null=True,
        blank=True,
    )
    channel_connection = models.ForeignKey(
        "contact_centres.ChannelConnection",
        on_delete=models.PROTECT,
        related_name="interactions",
        null=True,
        blank=True,
    )
    channel = models.CharField(max_length=20, choices=Channel.choices)
    direction = models.CharField(max_length=20, choices=Direction.choices)
    customer = models.ForeignKey(
        "customers.Customer",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="interactions",
    )
    queue = models.ForeignKey(
        "contact_centres.Queue",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="interactions",
    )
    assigned_agent = models.ForeignKey(
        "workforce.AgentProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="interactions",
    )
    assigned_user = models.ForeignKey(
        "identity.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_interactions",
    )

    # Provider call identity, unique within its connection.
    # Empty for interactions opened before a telephony leg exists.
    provider_call_id = models.CharField(max_length=255, blank=True, default="")
    customer_ref = models.CharField(max_length=255, blank=True, default="")
    metadata = models.JSONField(default=dict, blank=True)
    customer_verified = models.BooleanField(default=False)
    # Browser / designer test sessions (no PSTN). Still listed in History.
    is_simulation = models.BooleanField(default=False)
    from_number = models.CharField(max_length=32, blank=True)
    to_number = models.CharField(max_length=32, blank=True)

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.CREATED
    )
    # AI enrichment is tracked separately: a summary failure must never turn a
    # completed call into a failed call.
    ai_enrichment_status = models.CharField(
        max_length=20,
        choices=AIEnrichmentStatus.choices,
        default=AIEnrichmentStatus.NOT_APPLICABLE,
    )
    # When Ask Kora last indexed this conversation for search (ASK-CI-31).
    indexed_at = models.DateTimeField(null=True, blank=True)

    started_at = models.DateTimeField(null=True, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    disposition_code = models.CharField(max_length=80, blank=True)
    correlation_id = models.UUIDField(default=uuid.uuid4)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["channel_connection", "provider_call_id"],
                name="uniq_provider_call_per_connection",
            ),
            models.CheckConstraint(
                condition=models.Q(ended_at__isnull=True)
                | models.Q(answered_at__isnull=True)
                | models.Q(ended_at__gte=models.F("answered_at")),
                name="interaction_ended_after_answered",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "-started_at"],
                name="interaction_org_started_idx",
            ),
            models.Index(
                fields=["organisation", "status", "queue"],
                name="interaction_org_queue_idx",
            ),
            models.Index(
                fields=["organisation", "assigned_agent", "status"],
                name="interaction_org_agent_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.channel}:{self.provider_call_id} ({self.status})"

    @property
    def is_terminal(self) -> bool:
        return self.status in {
            self.Status.COMPLETED,
            self.Status.FAILED,
            self.Status.ABANDONED,
        }

    @property
    def correlation_ref(self) -> str:
        return f"corr_{self.correlation_id.hex}"


class InteractionParticipant(BaseModel):
    class ParticipantType(models.TextChoices):
        CUSTOMER = "customer", "Customer"
        AGENT = "agent", "Agent"
        VOICEBOT = "voicebot", "Voicebot"
        SUPERVISOR = "supervisor", "Supervisor"

    interaction = models.ForeignKey(
        Interaction,
        on_delete=models.CASCADE,
        related_name="participants",
    )
    participant_type = models.CharField(max_length=20, choices=ParticipantType.choices)
    participant_reference = models.CharField(max_length=255)
    joined_at = models.DateTimeField(null=True, blank=True)
    left_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["interaction", "participant_type"],
                name="participant_interaction_idx",
            ),
        ]


class InteractionEvent(UUIDModel):
    """Append-only record of an event that affected an interaction.

    Uniqueness is scoped by source so provider event IDs that are only unique
    per connection cannot collide across providers.
    """

    class Source(models.TextChoices):
        PROVIDER = "provider", "Provider"
        AGENT = "agent", "Agent"
        SYSTEM = "system", "System"
        WORKFLOW = "workflow", "Workflow"
        API = "api", "API"
        VOICE_AGENT = "voice_agent", "Voice agent"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        related_name="interaction_events",
    )
    interaction = models.ForeignKey(
        Interaction,
        on_delete=models.PROTECT,
        related_name="events",
    )
    source = models.CharField(max_length=20, choices=Source.choices)
    # For provider events this is the channel connection / provider account so
    # the dedup key is scoped correctly.
    source_scope = models.CharField(max_length=255, blank=True)
    source_event_id = models.CharField(max_length=255)
    event_type = models.CharField(max_length=100)

    occurred_at = models.DateTimeField(null=True, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    payload = models.JSONField(default=dict, blank=True)

    class Meta(UUIDModel.Meta):  # type: ignore[misc]
        constraints = [
            models.UniqueConstraint(
                fields=["source", "source_scope", "source_event_id"],
                name="uniq_interaction_source_event",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "interaction", "received_at"],
                name="interaction_event_time_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.source}:{self.event_type}:{self.source_event_id}"


class InteractionAssignment(BaseModel):
    if TYPE_CHECKING:
        interaction_id: UUID
        queue_id: UUID | None
        agent_id: UUID | None

    class Status(models.TextChoices):
        OFFERED = "offered", "Offered"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"
        TIMED_OUT = "timed_out", "Timed out"
        ENDED = "ended", "Ended"

    interaction = models.ForeignKey(
        Interaction,
        on_delete=models.CASCADE,
        related_name="assignments",
    )
    queue = models.ForeignKey(
        "contact_centres.Queue",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="assignments",
    )
    agent = models.ForeignKey(
        "workforce.AgentProfile",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="assignments",
    )
    attempt_id = models.UUIDField(default=uuid.uuid4, unique=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.OFFERED
    )
    assigned_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    reason = models.CharField(max_length=255, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["interaction", "attempt_id"],
                name="uniq_assignment_attempt",
            ),
        ]
        indexes = [
            models.Index(
                fields=["interaction", "status"],
                name="assignment_interaction_idx",
            ),
            models.Index(
                fields=["agent", "status"],
                name="assignment_agent_status_idx",
            ),
        ]


class InteractionSummary(BaseModel):
    if TYPE_CHECKING:
        interaction_id: UUID
        reviewed_by_id: UUID | None

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        IN_PROGRESS = "in_progress", "In progress"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
        REVIEWED = "reviewed", "Reviewed"

    class ReviewStatus(models.TextChoices):
        DRAFT = "draft", "Draft"
        ACCEPTED = "accepted", "Accepted"
        EDITED = "edited", "Edited"
        REJECTED = "rejected", "Rejected"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        related_name="interaction_summaries",
    )
    interaction = models.ForeignKey(
        Interaction,
        on_delete=models.CASCADE,
        related_name="summaries",
    )
    version = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    summary = models.TextField(blank=True)
    structured_outcome = models.JSONField(default=dict, blank=True)
    model_name = models.CharField(max_length=150, blank=True)
    prompt_version = models.CharField(max_length=50, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="kora_reviewed_summaries",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    executive_summary = models.TextField(blank=True)
    primary_intent = models.CharField(max_length=80, blank=True)
    issue_category = models.CharField(max_length=80, blank=True)
    disposition_draft = models.CharField(max_length=80, blank=True)
    review_status = models.CharField(
        max_length=20,
        choices=ReviewStatus.choices,
        default=ReviewStatus.DRAFT,
    )
    # For the agent's next conversation with this customer. The topic may be known
    # before an identity check; the note only after one.
    memory_topic = models.CharField(max_length=80, blank=True)
    memory_note = models.TextField(blank=True)
    temporal_executive_summary = models.TextField(blank=True)
    temporal_disposition = models.CharField(max_length=80, blank=True)
    temporal_summary_hash = models.CharField(max_length=64, blank=True)
    temporal_token_total = models.PositiveIntegerField(default=0)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["interaction", "version"],
                name="uniq_summary_version_per_interaction",
            ),
        ]

    def __str__(self) -> str:
        return f"summary:{self.interaction_id}:v{self.version}"


class QualityEvaluation(BaseModel):
    if TYPE_CHECKING:
        interaction_id: UUID

    """A scored quality review (INS-40/40a).

    The platform grades finished conversations against ``service-v1``. A failed
    grade keeps no score (``total_score`` is null) and records why, so it can be
    retried; it is never filled with placeholder numbers.
    """

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        FINAL = "final", "Final"
        FAILED = "failed", "Failed"

    class AgentAck(models.TextChoices):
        NONE = "none", "None"
        ACKNOWLEDGED = "acknowledged", "Acknowledged"
        DISPUTED = "disputed", "Disputed"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        related_name="quality_evaluations",
    )
    interaction = models.ForeignKey(
        Interaction,
        on_delete=models.CASCADE,
        related_name="quality_evaluations",
    )
    rubric_key = models.CharField(max_length=64)
    total_score = models.FloatField(default=0, null=True, blank=True)
    score_breakdown = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.DRAFT
    )
    # [{dimension, turn, start_ms, end_ms, note}] on the timeline's time axis.
    evidence: models.JSONField[Any] = models.JSONField(null=True, blank=True)
    failure_reason = models.CharField(max_length=200, blank=True, db_default="")
    attempts = models.PositiveSmallIntegerField(db_default=0)
    graded_at = models.DateTimeField(null=True, blank=True)
    model_name = models.CharField(max_length=128, blank=True, db_default="")
    prompt_version = models.CharField(max_length=64, blank=True, db_default="")
    latency_ms = models.PositiveIntegerField(null=True, blank=True)
    input_tokens = models.PositiveIntegerField(null=True, blank=True)
    output_tokens = models.PositiveIntegerField(null=True, blank=True)
    cost_usd = models.DecimalField(
        max_digits=12, decimal_places=6, null=True, blank=True
    )
    # [{author_user_id, author_name, body, created_at}]
    reviewer_notes: models.JSONField[Any] = models.JSONField(null=True, blank=True)
    agent_ack = models.CharField(
        max_length=20, choices=AgentAck.choices, db_default=AgentAck.NONE
    )
    dispute_note = models.TextField(blank=True, db_default="")
    acked_at = models.DateTimeField(null=True, blank=True)
    acked_by_user_id = models.UUIDField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["interaction", "rubric_key"],
                name="uniq_qa_inter_rubric",
            ),
        ]


class PostCallPipelineJob(BaseModel):
    """One enrichment stage. A completed core job is not billed again."""

    class Source(models.TextChoices):
        CELERY = "celery", "Celery"
        TEMPORAL = "temporal", "Temporal"

    class Stage(models.TextChoices):
        REDACTED = "redacted", "Redacted"
        CORE = "core", "Core"
        DEEP = "deep", "Deep"
        QA = "qa", "QA"
        FINAL = "final", "Final"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        related_name="postcall_jobs",
    )
    interaction = models.ForeignKey(
        Interaction,
        on_delete=models.CASCADE,
        related_name="postcall_jobs",
    )
    source = models.CharField(max_length=20, choices=Source.choices)
    stage = models.CharField(max_length=20, choices=Stage.choices)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    estimated_cost_usd = models.FloatField(default=0)
    result = models.JSONField(default=dict, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["interaction", "source", "stage"],
                name="uniq_postcall_stage",
            ),
        ]


class CallRecording(BaseModel):
    if TYPE_CHECKING:
        interaction_id: UUID

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        AVAILABLE = "available", "Available"
        FAILED = "failed", "Failed"
        PURGED = "purged", "Purged"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        related_name="call_recordings",
    )
    interaction = models.ForeignKey(
        Interaction,
        on_delete=models.CASCADE,
        related_name="recordings",
    )
    object_key = models.CharField(max_length=1024, blank=True)
    storage_kind = models.CharField(max_length=40, default="object_storage")
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    retention_due_at = models.DateTimeField(null=True, blank=True)
    purged_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "status", "retention_due_at"],
                name="recording_org_retention_idx",
            ),
            models.Index(
                fields=["interaction"],
                name="recording_interaction_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"recording:{self.interaction_id}:{self.object_key or self.storage_kind}"


class CallTranscript(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID
        interaction_id: UUID

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        AVAILABLE = "available", "Available"
        FAILED = "failed", "Failed"
        PURGED = "purged", "Purged"

    class Format(models.TextChoices):
        JSON = "json", "JSON"
        TEXT = "text", "Text"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        related_name="call_transcripts",
    )
    interaction = models.ForeignKey(
        Interaction,
        on_delete=models.CASCADE,
        related_name="transcripts",
    )
    format = models.CharField(max_length=20, choices=Format.choices)
    storage_key = models.CharField(max_length=1024, blank=True)
    word_count = models.PositiveIntegerField(default=0)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    retention_due_at = models.DateTimeField(null=True, blank=True)
    purged_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "status", "retention_due_at"],
                name="transcript_org_retention_idx",
            ),
            models.Index(
                fields=["interaction"],
                name="transcript_interaction_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"transcript:{self.interaction_id}:{self.format}"


class VerificationChallenge(BaseModel):
    if TYPE_CHECKING:
        interaction_id: UUID

    """One-time code issued before a protected tool lookup."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        VERIFIED = "verified", "Verified"
        FAILED = "failed", "Failed"
        EXPIRED = "expired", "Expired"

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        related_name="verification_challenges",
    )
    interaction = models.ForeignKey(
        Interaction,
        on_delete=models.CASCADE,
        related_name="verification_challenges",
    )
    code_hash = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["interaction", "status"],
                name="idv_challenge_status_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"challenge:{self.interaction_id}:{self.status}"
