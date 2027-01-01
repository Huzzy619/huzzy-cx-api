"""Voice agent configuration and session models.

Kora CX is multi-tenant: a fintech configures its own voice agent through
versioned, immutable configuration records rather than deploying code. Tenant
users never submit executable graph definitions or arbitrary tool code.
"""

from typing import TYPE_CHECKING
from uuid import UUID

from django.conf import settings
from django.db import models

from apps.common.models import BaseModel
from apps.voice_agents.provider_catalog import DEFAULT_LANGUAGE

if TYPE_CHECKING:
    from django.db.models.manager import RelatedManager


class VoiceAgent(BaseModel):
    if TYPE_CHECKING:
        organisation_id: UUID
        contact_centre_id: UUID | None
        active_version_id: UUID | None
        versions: RelatedManager[VoiceAgentVersion]

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Paused"
        ARCHIVED = "archived", "Archived"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="voice_agents",
    )
    contact_centre = models.ForeignKey(
        "contact_centres.ContactCentre",
        on_delete=models.PROTECT,
        related_name="voice_agents",
    )
    name = models.CharField(max_length=120)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.DRAFT
    )
    active_version = models.ForeignKey(
        "voice_agents.VoiceAgentVersion",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "name"],
                name="uniq_voice_agent_name_per_org",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "status"],
                name="voice_agent_org_status_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class VoiceAgentVersion(BaseModel):
    if TYPE_CHECKING:
        voice_agent_id: UUID
        published_by_id: UUID | None

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        ARCHIVED = "archived", "Archived"

    voice_agent = models.ForeignKey(
        VoiceAgent,
        on_delete=models.PROTECT,
        related_name="versions",
    )
    version = models.PositiveSmallIntegerField()
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.DRAFT
    )
    # Validated, non-executable configuration. Secrets are never stored here.
    config = models.JSONField(default=dict, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="kora_published_voice_versions",
    )
    # Set on a rollback: the version whose config this one republished (STUDIO-42).
    source_version = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["voice_agent", "version"],
                name="uniq_voice_agent_version",
            ),
        ]
        indexes = [
            models.Index(
                fields=["voice_agent", "status"],
                name="voice_version_agent_status_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.voice_agent_id}:v{self.version}"

    @property
    def is_published(self) -> bool:
        return self.status == self.Status.PUBLISHED


class VoiceSession(BaseModel):
    if TYPE_CHECKING:
        interaction_id: UUID
        organisation_id: UUID
        voice_agent_version_id: UUID | None
        verified_customer_id: UUID | None
        workflow_run_id: UUID | None

    """One real-time execution of an interaction through the voice engine.

    An ``Interaction`` is the durable contact-centre record; a ``VoiceSession``
    is the live media/conversation execution and references the exact agent
    version used so a call can be investigated later.
    """

    class Status(models.TextChoices):
        INITIALIZING = "initializing", "Initializing"
        ACTIVE = "active", "Active"
        ENDED = "ended", "Ended"
        FAILED = "failed", "Failed"

    class AuthenticationStatus(models.TextChoices):
        NOT_REQUIRED = "not_required", "Not required"
        PENDING = "pending", "Pending"
        VERIFIED = "verified", "Verified"
        # Not checked: the business goes by the phone number.
        BY_NUMBER = "by_number", "Known by phone number"
        FAILED = "failed", "Failed"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="voice_sessions",
    )
    interaction = models.ForeignKey(
        "interactions.Interaction",
        on_delete=models.PROTECT,
        related_name="voice_sessions",
    )
    # Nullable until an agent version is published (S05). Ingress still records
    # the LiveKit room so the call can be correlated.
    voice_agent_version = models.ForeignKey(
        VoiceAgentVersion,
        on_delete=models.PROTECT,
        related_name="sessions",
        null=True,
        blank=True,
    )
    # Set when an orchestrated Agent canvas node owns this session.
    workflow_run = models.ForeignKey(
        "workflows.WorkflowRun",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="voice_sessions",
    )
    workflow_node_id = models.CharField(max_length=64, blank=True, default="")
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.INITIALIZING
    )
    engine_provider = models.CharField(max_length=40, default="livekit")

    class MediaPlane(models.TextChoices):
        SELF_HOSTED = "self_hosted", "Self-hosted"
        CLOUD = "cloud", "Managed cloud"

    # Which LiveKit server holds the room. See telephony.services.media_plane.
    media_plane = models.CharField(
        max_length=20, choices=MediaPlane.choices, default=MediaPlane.SELF_HOSTED
    )
    # Set when a human takes over, before the assistant is removed. From then
    # on the assistant's job ending says nothing about the call.
    ai_leg_ended_at = models.DateTimeField(null=True, blank=True)
    # Claimed by whichever of the webhook and the worker reports an inbound
    # call first, so the workflow and recording hooks run once.
    ingress_hooks_at = models.DateTimeField(null=True, blank=True)
    room_name = models.CharField(max_length=255, blank=True)
    engine_session_reference = models.CharField(max_length=255, blank=True)
    language = models.CharField(max_length=20, default=DEFAULT_LANGUAGE)

    authentication_status = models.CharField(
        max_length=20,
        choices=AuthenticationStatus.choices,
        default=AuthenticationStatus.NOT_REQUIRED,
    )
    # The business's choice when this conversation started (IdentityCheck.Method).
    identity_method = models.CharField(max_length=20, blank=True, default="")
    verified_customer = models.ForeignKey(
        "customers.Customer",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="voice_sessions",
    )

    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    termination_reason = models.CharField(max_length=120, blank=True)
    # AgentSession option for SIP audio. Applied by the voice worker in S05.
    noise_cancellation = models.CharField(max_length=40, default="BVCTelephony")
    egress_id = models.CharField(max_length=128, blank=True)
    hook_error = models.TextField(blank=True)
    decision_trace = models.JSONField(default=list, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["engine_provider", "room_name"],
                condition=~models.Q(room_name=""),
                name="uniq_voice_engine_room",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "status"],
                name="voice_session_org_status_idx",
            ),
            models.Index(
                fields=["interaction", "status"],
                name="voice_session_interaction_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"voice-session:{self.id}"

    def is_verified(self) -> bool:
        return (
            self.authentication_status == self.AuthenticationStatus.VERIFIED
            and self.verified_customer_id is not None
        )

    def knows_customer(self) -> bool:
        """Whether this customer's private details may be used.

        True after an identity check, or when the business goes by the number.
        """

        return self.verified_customer_id is not None and (
            self.authentication_status
            in {
                self.AuthenticationStatus.VERIFIED,
                self.AuthenticationStatus.BY_NUMBER,
            }
        )


class IdentityVerificationAttempt(BaseModel):
    if TYPE_CHECKING:
        voice_session_id: UUID

    """Audit and rate-limit record for a caller identity-verification attempt.

    Verification factors (an OTP, a date of birth, a PIN) are never persisted;
    only the outcome and a coarse failure reason are stored. This is what makes
    the voicebot's verification workflow auditable and bounded.
    """

    class Status(models.TextChoices):
        VERIFIED = "verified", "Verified"
        FAILED = "failed", "Failed"
        LOCKED_OUT = "locked_out", "Locked out"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="identity_verification_attempts",
    )
    voice_session = models.ForeignKey(
        VoiceSession,
        on_delete=models.CASCADE,
        related_name="verification_attempts",
    )
    method = models.CharField(max_length=40, default="factor")
    status = models.CharField(max_length=20, choices=Status.choices)
    attempt_number = models.PositiveSmallIntegerField(default=1)
    failure_reason = models.CharField(max_length=80, blank=True)
    customer = models.ForeignKey(
        "customers.Customer",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verification_attempts",
    )

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["voice_session", "created_at"],
                name="identity_attempt_session_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"verify:{self.voice_session_id}:{self.status}"


class VoiceToolInvocation(BaseModel):
    """Lifecycle record of a voicebot tool call.

    ``input_digest`` is a hash for correlation; raw sensitive arguments are
    never persisted. Security-relevant authorization decisions are also
    captured through the audit mechanism.
    """

    class Status(models.TextChoices):
        REQUESTED = "requested", "Requested"
        SUCCEEDED = "succeeded", "Succeeded"
        DENIED = "denied", "Denied"
        FAILED = "failed", "Failed"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="voice_tool_invocations",
    )
    voice_session = models.ForeignKey(
        VoiceSession,
        on_delete=models.CASCADE,
        related_name="tool_invocations",
    )
    interaction = models.ForeignKey(
        "interactions.Interaction",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="voice_tool_invocations",
    )
    tool_name = models.CharField(max_length=80)
    tool_version = models.CharField(max_length=20, default="1")
    idempotency_key = models.CharField(max_length=255)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.REQUESTED
    )
    requested_by = models.CharField(max_length=80, default="voice_worker")
    approved_by = models.CharField(max_length=80, blank=True)
    input_digest = models.CharField(max_length=64, blank=True)
    result_reference = models.CharField(max_length=255, blank=True)
    result = models.JSONField(default=dict, blank=True)
    error_code = models.CharField(max_length=80, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "idempotency_key"],
                name="uniq_voice_tool_idempotency",
            ),
        ]
        indexes = [
            models.Index(
                fields=["voice_session", "tool_name"],
                name="voice_tool_session_tool_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.tool_name}:{self.status}"


class VoiceAgentScenarioGroup(BaseModel):
    """Org-scoped scenario pack for Cloud graded simulations."""

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="voice_agent_scenario_groups",
    )
    voice_agent = models.ForeignKey(
        VoiceAgent,
        on_delete=models.CASCADE,
        related_name="scenario_groups",
    )
    name = models.CharField(max_length=120)
    # List of {id, instructions, agent_expectations, userdata?}
    scenarios = models.JSONField(default=list, blank=True)
    is_builtin = models.BooleanField(default=False)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "voice_agent"],
                name="va_scenario_org_agent_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class CloudSimulationRun(BaseModel):
    if TYPE_CHECKING:
        voice_agent_id: UUID
        voice_agent_version_id: UUID
        scenario_group_id: UUID | None

    class Mode(models.TextChoices):
        TEXT = "text", "Text"
        AUDIO = "audio", "Audio"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="cloud_simulation_runs",
    )
    voice_agent = models.ForeignKey(
        VoiceAgent,
        on_delete=models.CASCADE,
        related_name="cloud_simulation_runs",
    )
    voice_agent_version = models.ForeignKey(
        VoiceAgentVersion,
        on_delete=models.PROTECT,
        related_name="cloud_simulation_runs",
    )
    scenario_group = models.ForeignKey(
        VoiceAgentScenarioGroup,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="runs",
    )
    mode = models.CharField(max_length=20, choices=Mode.choices, default=Mode.TEXT)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    livekit_run_id = models.CharField(max_length=120, blank=True, default="")
    credits_held = models.PositiveIntegerField(default=0)
    credits_settled = models.BooleanField(default=False)
    hold_ledger_id = models.UUIDField(null=True, blank=True)
    summary = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True, default="")
    created_by_id = models.UUIDField(null=True, blank=True)
    idempotency_key = models.CharField(max_length=255, blank=True, default="")

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "-created_at"],
                name="cloud_sim_org_created_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.voice_agent_id}:{self.status}"


class ChatTestThread(BaseModel):
    if TYPE_CHECKING:
        voice_agent_version_id: UUID

    """Included text Simulation thread (no LiveKit, no credits)."""

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="chat_test_threads",
    )
    voice_agent = models.ForeignKey(
        VoiceAgent,
        on_delete=models.CASCADE,
        related_name="chat_test_threads",
    )
    voice_agent_version = models.ForeignKey(
        VoiceAgentVersion,
        on_delete=models.PROTECT,
        related_name="chat_test_threads",
    )
    thread_key = models.CharField(max_length=120)
    messages = models.JSONField(default=list, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "voice_agent", "thread_key"],
                name="uniq_chat_test_thread",
            ),
        ]


class VoiceAgentScenario(BaseModel):
    """One test-suite scenario (STUDIO-30): a caller, a goal and assertions.

    ``assertions`` holds only deterministic checks the scorer understands:
    ``outcome`` (resolved | handoff), ``must_call`` / ``must_not_call`` (tool
    names), ``idv_state`` (verified | not_verified), ``max_turns`` and
    ``banned_phrases``.
    """

    if TYPE_CHECKING:
        voice_agent_id: UUID
        group_id: UUID | None

    class Source(models.TextChoices):
        MANUAL = "manual", "Manual"
        TEMPLATE = "template", "Template"
        CONVERSATION = "conversation", "Conversation"
        TRY_IT = "try_it", "Try it session"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="voice_agent_scenarios",
    )
    voice_agent = models.ForeignKey(
        VoiceAgent, on_delete=models.CASCADE, related_name="scenarios"
    )
    group = models.ForeignKey(
        VoiceAgentScenarioGroup,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="suite_scenarios",
    )
    name = models.CharField(max_length=120)
    persona = models.TextField(blank=True, default="")
    goal = models.TextField(blank=True, default="")
    opening = models.TextField(blank=True, default="")
    # What a good agent does here. Only the judge reads it, never the caller.
    expectation = models.TextField(blank=True, default="")
    # Optional scripted caller turns after the opening; used instead of the
    # simulated-caller model while lines remain.
    script = models.JSONField(default=list, blank=True)
    assertions = models.JSONField(default=dict, blank=True)
    critical = models.BooleanField(default=False)
    judge_enabled = models.BooleanField(default=False)
    source = models.CharField(
        max_length=20, choices=Source.choices, default=Source.MANUAL
    )
    source_interaction_id = models.UUIDField(null=True, blank=True)
    created_by_id = models.UUIDField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "voice_agent"],
                name="va_suite_scenario_agent_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class SuiteRun(BaseModel):
    """One run of an agent's test suite against a draft or version (STUDIO-31)."""

    if TYPE_CHECKING:
        voice_agent_id: UUID
        voice_agent_version_id: UUID
        organisation_id: UUID

    class Mode(models.TextChoices):
        TEXT = "text", "Text"
        AUDIO = "audio", "Audio"

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="suite_runs",
    )
    voice_agent = models.ForeignKey(
        VoiceAgent, on_delete=models.CASCADE, related_name="suite_runs"
    )
    voice_agent_version = models.ForeignKey(
        VoiceAgentVersion, on_delete=models.PROTECT, related_name="suite_runs"
    )
    # Hash of the exact config that ran; the publish gate matches on it, so an
    # autosave after the run makes the run stale.
    config_hash = models.CharField(max_length=64, db_index=True)
    # The config and the scenario contents together (studio.suite_hash): a run
    # only vouches for a version while neither has changed.
    suite_hash = models.CharField(max_length=64, blank=True, default="", db_index=True)
    mode = models.CharField(max_length=10, choices=Mode.choices, default=Mode.TEXT)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.QUEUED
    )
    total = models.PositiveIntegerField(default=0)
    completed = models.PositiveIntegerField(default=0)
    passed = models.PositiveIntegerField(default=0)
    failed = models.PositiveIntegerField(default=0)
    critical_failed = models.PositiveIntegerField(default=0)
    credits_charged = models.PositiveIntegerField(default=0)
    allowance_used = models.PositiveIntegerField(default=0)
    hold_ledger_id = models.UUIDField(null=True, blank=True)
    created_by_id = models.UUIDField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True, default="")

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["voice_agent", "-created_at"], name="suite_run_agent_idx"
            ),
        ]

    def __str__(self) -> str:
        return f"suite-run:{self.id}:{self.status}"


class ScenarioResult(BaseModel):
    if TYPE_CHECKING:
        run_id: UUID
        scenario_id: UUID | None

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        PASSED = "passed", "Passed"
        FAILED = "failed", "Failed"
        ERROR = "error", "Error"

    run = models.ForeignKey(SuiteRun, on_delete=models.CASCADE, related_name="results")
    scenario = models.ForeignKey(
        VoiceAgentScenario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="results",
    )
    # What ran, so a later edit to the scenario does not rewrite history.
    scenario_snapshot = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    passed = models.BooleanField(null=True, blank=True)
    critical = models.BooleanField(default=False)
    assertion_results = models.JSONField(default=list, blank=True)
    judge = models.JSONField(default=dict, blank=True)
    transcript = models.JSONField(default=list, blank=True)
    thread_key = models.CharField(max_length=120, blank=True, default="")
    cost_credits = models.PositiveIntegerField(default=0)
    charged_from = models.CharField(max_length=20, blank=True, default="")
    duration_ms = models.PositiveIntegerField(null=True, blank=True)
    error = models.TextField(blank=True, default="")

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(fields=["run", "status"], name="scenario_result_run_idx"),
        ]


class WorkspaceUsageCounter(BaseModel):
    """Monthly included-run counter (STUDIO-33a)."""

    if TYPE_CHECKING:
        organisation_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="suite_usage_counters",
    )
    month = models.DateField()
    text_runs = models.PositiveIntegerField(default=0)
    # AI replies on WhatsApp and chat, in credits, included or charged.
    text_agent_credits = models.PositiveIntegerField(default=0)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "month"], name="uniq_usage_counter_month"
            ),
        ]
