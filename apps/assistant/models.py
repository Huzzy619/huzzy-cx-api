"""Ask Kora records: threads, a message projection, and one row per run.

The LangGraph checkpoint is the source of truth for a conversation
(ASK-DEC-10). These tables hold what the checkpoint can't answer cheaply:
who owns a thread, the thread list, searchable text, and what each run cost.
"""

from datetime import time
from typing import TYPE_CHECKING
from uuid import UUID

from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVectorField
from django.db import models

from apps.common.models import BaseModel


class AssistantThread(BaseModel):
    """One conversation. Its id is the AG-UI ``threadId`` and the LangGraph
    ``thread_id`` (ASK-AGUI-03). Archiving sets ``archived_at``."""

    if TYPE_CHECKING:
        organisation_id: UUID
        user_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="assistant_threads",
    )
    user = models.ForeignKey(
        "identity.User",
        on_delete=models.CASCADE,
        related_name="assistant_threads",
    )
    title = models.CharField(max_length=200, blank=True, default="")
    pinned = models.BooleanField(default=False)
    last_message_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["user", "organisation", "-last_message_at"],
                name="assistant_thread_user_idx",
            ),
        ]


class AssistantMessage(BaseModel):
    """The text of a user or assistant message, copied from the checkpoint
    after each run, for thread previews and search."""

    class Role(models.TextChoices):
        USER = "user", "User"
        ASSISTANT = "assistant", "Assistant"

    if TYPE_CHECKING:
        thread_id: UUID

    thread = models.ForeignKey(
        AssistantThread, on_delete=models.CASCADE, related_name="messages"
    )
    # The LangChain message id in the checkpoint.
    message_id = models.CharField(max_length=128)
    role = models.CharField(max_length=20, choices=Role.choices)
    text = models.TextField()
    # User messages: the page context sent with them, ids and keys only
    # (ASK-CTX-41).
    context = models.JSONField(null=True, blank=True)
    # Assistant answers: the surfaces shown with them, as A2UI operations
    # (ASK-UI-07), and what was looked up for them, for "How I got this"
    # (ASK-UX-30). Both as they were when the answer was given.
    a2ui = models.JSONField(null=True, blank=True)
    provenance = models.JSONField(null=True, blank=True)
    # Assistant answers: how to build those surfaces again, one entry per
    # piece ({tool, args, kind, title}), for "Save to Reports" (AK09).
    recipe = models.JSONField(null=True, blank=True)

    class Rating(models.TextChoices):
        HELPFUL = "up", "Helpful"
        NOT_HELPFUL = "down", "Not helpful"

    class FeedbackReason(models.TextChoices):
        WRONG_NUMBERS = "wrong_numbers", "Wrong numbers"
        NOT_WHAT_I_ASKED = "not_what_i_asked", "Not what I asked"
        TOO_SLOW = "too_slow", "Too slow"
        OTHER = "other", "Other"

    # Assistant messages: the user's feedback (ASK-UX-23).
    rating = models.CharField(max_length=8, choices=Rating.choices, blank=True)
    feedback_reason = models.CharField(
        max_length=32, choices=FeedbackReason.choices, blank=True
    )
    feedback_comment = models.TextField(blank=True)
    feedback_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["thread", "message_id"],
                name="uniq_assistant_message_per_thread",
            ),
        ]


class AssistantRun(BaseModel):
    """One request to the agent: what it cost and how it ended."""

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        INTERRUPTED = "interrupted", "Waiting for the user"
        STOPPED = "stopped", "Stopped"
        FAILED = "failed", "Failed"

    if TYPE_CHECKING:
        organisation_id: UUID
        user_id: UUID
        thread_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="assistant_runs",
    )
    user = models.ForeignKey(
        "identity.User",
        on_delete=models.CASCADE,
        related_name="assistant_runs",
    )
    thread = models.ForeignKey(
        AssistantThread, on_delete=models.CASCADE, related_name="runs"
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.RUNNING
    )
    error_code = models.CharField(max_length=64, blank=True, default="")
    # Over the daily credit cap: short answer, no tools.
    degraded = models.BooleanField(default=False)
    models_used = models.JSONField(default=list, blank=True)
    prompt_hash = models.CharField(max_length=64, blank=True, default="")
    # One entry per tool call: tool, argument hash, scope, rows, masked and
    # removed values, milliseconds, status (ASK-SEC-12).
    tool_calls = models.JSONField(default=list, blank=True)
    # The answer kept a figure no tool result supports (ASK-ARCH-25).
    ungrounded = models.BooleanField(default=False)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    credits = models.PositiveIntegerField(default=0)
    first_token_ms = models.PositiveIntegerField(null=True, blank=True)
    duration_ms = models.PositiveIntegerField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "-created_at"],
                name="assistant_run_org_idx",
            ),
        ]


class InteractionChunk(BaseModel):
    """A searchable piece of a finished conversation (ASK-CI-30): its summary,
    or a window of its transcript or messages with the seconds it covers.

    The text is kept here with a full-text index, so search works without a
    vector store; when one is configured it holds the same chunks' vectors
    under the same ids. Results are always read back from this table with
    the user's access applied (ASK-CI-32). Retention deletes transcript and
    message chunks with the transcript (ASK-CI-31).
    """

    if TYPE_CHECKING:
        organisation_id: UUID
        interaction_id: UUID

    class Kind(models.TextChoices):
        SUMMARY = "summary", "Summary"
        TRANSCRIPT = "transcript", "Transcript"
        MESSAGES = "messages", "Messages"

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="interaction_chunks",
    )
    interaction = models.ForeignKey(
        "interactions.Interaction",
        on_delete=models.CASCADE,
        related_name="search_chunks",
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    position = models.PositiveIntegerField(default=0)
    # Seconds from the start of the recording (voice) or conversation.
    t_start = models.FloatField(null=True, blank=True)
    t_end = models.FloatField(null=True, blank=True)
    # Seconds of each line of ``text``, so an answer can play from the line
    # that matched rather than from the start of the window.
    line_times = models.JSONField(default=list, blank=True)
    text = models.TextField()
    search = SearchVectorField(null=True)

    class Meta(BaseModel.Meta):
        indexes = [
            GinIndex(fields=["search"], name="assistant_chunk_search_idx"),
            models.Index(
                fields=["organisation", "interaction"],
                name="assistant_chunk_inter_idx",
            ),
        ]


# Action plans (AK07, ASK-PLAN §2) ------------------------------------------------


def default_write_roles() -> list[str]:
    """Kora makes changes for owners and admins until other roles are turned
    on (ASK-PLAN-52)."""

    return ["owner", "admin"]


class AssistantSettings(BaseModel):
    """What Ask Kora may do in one organisation (ASK-PLAN-52)."""

    if TYPE_CHECKING:
        organisation_id: UUID

    organisation = models.OneToOneField(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="assistant_settings",
    )
    # "Allow Ask Kora to make changes": off hides every write tool.
    writes_enabled = models.BooleanField(default=True)
    # Roles that may have Kora make changes for them.
    write_roles = models.JSONField(default=default_write_roles, blank=True)
    # Voice mode and dictation (AK15): the organisation can switch voice off,
    # and can make dictation use our speech service instead of the device's.
    voice_enabled = models.BooleanField(default=True)
    force_own_speech = models.BooleanField(default=False)
    # Show Kora (AK19): the organisation can stop people sharing a screen,
    # camera or selected area with Ask Kora.
    allow_sharing = models.BooleanField(default=True)
    # Operate the screen (AK21): require a plan, not a one-line confirmation,
    # for changes others will see.
    confirm_shared_with_plan = models.BooleanField(default=False)


class AssistantUserSettings(BaseModel):
    """One person's voice choices in one organisation (AK22). Never shared:
    the app reads and writes only the signed-in person's own row."""

    if TYPE_CHECKING:
        organisation_id: UUID
        user_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="assistant_user_settings",
    )
    user = models.ForeignKey(
        "identity.User",
        on_delete=models.CASCADE,
        related_name="assistant_user_settings",
    )
    # A slug from apps.assistant.voices.catalogue; empty means the default.
    voice_id = models.CharField(max_length=40, blank=True, default="")
    captions_on = models.BooleanField(default=True)
    # Null until the person has pressed OK on the first-time welcome.
    voice_welcome_seen_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "user"],
                name="assistant_user_settings_one_per_person",
            )
        ]


class AssistantPlan(BaseModel):
    """Changes Kora proposed, which run only after the user approves them."""

    class Status(models.TextChoices):
        AWAITING_USER = "awaiting_user", "Waiting for you"
        AWAITING_APPROVAL = "awaiting_approval", "Waiting for approval"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Done"
        PARTIALLY_SUCCEEDED = "partially_succeeded", "Partly done"
        FAILED = "failed", "Failed"
        REJECTED = "rejected", "Rejected"
        CANCELLED = "cancelled", "Stopped"
        UNDONE = "undone", "Undone"

    if TYPE_CHECKING:
        organisation_id: UUID
        thread_id: UUID
        created_by_id: UUID
        approved_by_id: UUID | None
        source_plan_id: UUID | None

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="assistant_plans",
    )
    thread = models.ForeignKey(
        AssistantThread, on_delete=models.CASCADE, related_name="plans"
    )
    created_by = models.ForeignKey(
        "identity.User", on_delete=models.CASCADE, related_name="assistant_plans"
    )
    # The id of the model's first write call: drafting the same turn again
    # (a graph node re-runs when it resumes) finds this plan.
    source_call_id = models.CharField(max_length=128)
    tool_call_ids = models.JSONField(default=list, blank=True)
    title = models.CharField(max_length=200)
    rationale = models.TextField(blank=True, default="")
    status = models.CharField(
        max_length=24, choices=Status.choices, default=Status.AWAITING_USER
    )
    # Bumped on every edit; an approval must name the current one (ASK-PLAN-12).
    revision = models.PositiveIntegerField(default=1)
    expires_at = models.DateTimeField()
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        "identity.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    workflow_id = models.CharField(max_length=200, blank=True, default="")
    finished_at = models.DateTimeField(null=True, blank=True)

    class Origin(models.TextChoices):
        CHAT = "chat", "Proposed in a conversation"
        UNDO = "undo", "Undo of another plan"
        RETRY = "retry", "Retry of another plan's failed steps"

    # Undo and retry plans are drafted from a settled plan, not by the model;
    # they are approved on their card, not through the conversation's pause.
    origin = models.CharField(max_length=8, choices=Origin.choices, default=Origin.CHAT)
    source_plan = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="follow_ups",
    )
    # A step needs someone else's approval or the plan touches billing: the
    # user confirms it's them before approving (ASK-PLAN-24).
    needs_step_up = models.BooleanField(default=False)

    class ApprovedVia(models.TextChoices):
        TAP = "tap", "Tapped approve"
        VOICE = "voice", "Said yes"

    # A clear spoken yes was accepted for this revision (AK17). Editing the
    # plan raises its revision, which makes the yes void.
    spoken_ok_revision = models.PositiveIntegerField(null=True, blank=True)
    approved_via = models.CharField(
        max_length=8, choices=ApprovedVia.choices, default=ApprovedVia.TAP
    )

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["thread", "source_call_id"],
                name="assistant_plan_source_call_uniq",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organisation", "created_by", "-created_at"],
                name="assistant_plan_user_idx",
            ),
        ]


class PlanStep(BaseModel):
    """One change in a plan: a write tool call, previewed by code."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        BLOCKED = "blocked", "Blocked"
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Done"
        FAILED = "failed", "Failed"
        SKIPPED = "skipped", "Skipped"
        CANCELLED = "cancelled", "Stopped"
        UNKNOWN = "unknown", "Not sure yet"
        AWAITING_APPROVAL = "awaiting_approval", "Waiting for approval"

    class Risk(models.TextChoices):
        LOW = "low", "Low"
        MEDIUM = "medium", "Medium"
        HIGH = "high", "High"

    if TYPE_CHECKING:
        plan_id: UUID

    plan = models.ForeignKey(
        AssistantPlan, on_delete=models.CASCADE, related_name="steps"
    )
    index = models.PositiveSmallIntegerField()
    tool_name = models.CharField(max_length=80)
    tool_call_id = models.CharField(max_length=128, blank=True, default="")
    args = models.JSONField(default=dict)
    args_hash = models.CharField(max_length=64)
    # Plain words for the step and its before → after, from the tool's dry run.
    description = models.TextField(blank=True, default="")
    preview = models.JSONField(default=dict, blank=True)
    risk = models.CharField(max_length=8, choices=Risk.choices, default=Risk.LOW)
    depends_on = models.JSONField(default=list, blank=True)
    included = models.BooleanField(default=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.DRAFT
    )
    blocked_reason = models.TextField(blank=True, default="")
    idempotency_key = models.CharField(max_length=200, blank=True, default="")
    attempts = models.PositiveSmallIntegerField(default=0)
    result = models.JSONField(null=True, blank=True)
    error_code = models.CharField(max_length=64, blank=True, default="")
    error_text = models.TextField(blank=True, default="")
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    # The step that reverses this one ({tool, args, description}), from the
    # tool's inverse; offered by Undo until ``undo_until`` (ASK-PLAN-40).
    inverse = models.JSONField(null=True, blank=True)
    undo_until = models.DateTimeField(null=True, blank=True)
    # "Until 15:00": the inverse runs by itself at this time.
    revert_at = models.DateTimeField(null=True, blank=True)
    reverted_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        ordering = ["plan", "index"]
        constraints = [
            models.UniqueConstraint(
                fields=["plan", "index"], name="assistant_plan_step_index_uniq"
            ),
        ]


class AssistantReminder(BaseModel):
    """A reminder Kora set for a user (the ``create_reminder`` tool)."""

    if TYPE_CHECKING:
        organisation_id: UUID
        user_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="assistant_reminders",
    )
    user = models.ForeignKey(
        "identity.User", on_delete=models.CASCADE, related_name="assistant_reminders"
    )
    text = models.CharField(max_length=300)
    remind_at = models.DateTimeField()
    delivered_at = models.DateTimeField(null=True, blank=True)
    # The plan step that set it: running the step again finds this row.
    idempotency_key = models.CharField(max_length=200, unique=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["delivered_at", "remind_at"],
                name="assistant_reminder_due_idx",
            ),
        ]


class AssistantEffect(BaseModel):
    """What a plan step changed, by its idempotency key (AK08).

    For tools whose change has no key of its own (a transfer, a callback,
    a queue setting), the step records the outcome here after making the
    change. ``observe`` reads it, so a step that runs again finds it done.
    """

    if TYPE_CHECKING:
        organisation_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="assistant_effects",
    )
    idempotency_key = models.CharField(max_length=200, unique=True)
    tool_name = models.CharField(max_length=80)
    result = models.JSONField(default=dict, blank=True)


class SavedAnswer(BaseModel):
    """An answer saved to Reports (AK09, ASK-UX-25).

    It keeps the lookups behind the answer's surfaces, not their data.
    Opening it runs them again as the viewer, so the numbers are fresh and
    the viewer only sees what they may see. Relative periods ("last 7
    days") stay relative.
    """

    class Visibility(models.TextChoices):
        PRIVATE = "private", "Only me"
        ORGANISATION = "organisation", "My organisation"

    if TYPE_CHECKING:
        organisation_id: UUID
        created_by_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="assistant_saved_answers",
    )
    created_by = models.ForeignKey(
        "identity.User",
        on_delete=models.CASCADE,
        related_name="assistant_saved_answers",
    )
    title = models.CharField(max_length=200)
    question = models.TextField(blank=True)
    # [{tool, args, kind, title}], from the answer's recipe.
    recipe = models.JSONField(default=list)
    visibility = models.CharField(
        max_length=20, choices=Visibility.choices, default=Visibility.PRIVATE
    )
    # Every permission the recipe's tools need: a viewer without them all
    # can't open it.
    required_permissions = models.JSONField(default=list, blank=True)
    source_message = models.ForeignKey(
        AssistantMessage,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="saved_answers",
    )
    last_opened_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "-created_at"],
                name="assistant_saved_org_idx",
            ),
        ]


class InsightConfig(BaseModel):
    """The organisation's daily insights settings (AK10, ASK-DI-30). Owners
    and admins edit them (``insights:configure``)."""

    class Days(models.TextChoices):
        ALL = "all", "Every day"
        WEEKDAYS = "weekdays", "Weekdays only"

    class Sensitivity(models.TextChoices):
        QUIETER = "quieter", "Quieter"
        BALANCED = "balanced", "Balanced"
        MORE = "more", "More"

    if TYPE_CHECKING:
        organisation_id: UUID
        updated_by_id: UUID | str | None

    organisation = models.OneToOneField(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="insight_config",
    )
    enabled = models.BooleanField(default=False)
    run_at_local = models.TimeField(default=time(6, 30))
    # Blank: the organisation's time zone.
    timezone = models.CharField(max_length=64, blank=True)
    days = models.CharField(max_length=10, choices=Days.choices, default=Days.ALL)
    # Detector keys; empty means all of them.
    focus = models.JSONField(default=list, blank=True)
    # Only these channels and queues; empty means all.
    channels = models.JSONField(default=list, blank=True)
    queue_ids = models.JSONField(default=list, blank=True)
    sensitivity = models.CharField(
        max_length=10, choices=Sensitivity.choices, default=Sensitivity.BALANCED
    )
    max_items = models.PositiveSmallIntegerField(default=6)
    audience_roles = models.JSONField(default=list, blank=True)
    # {channel: [roles]} for inbox, email and push; Reports always shows it.
    delivery = models.JSONField(default=dict, blank=True)
    # Steps added to a detector's threshold by feedback (ASK-DI-40), and why.
    adjustments = models.JSONField(default=dict, blank=True)
    previews_on = models.DateField(null=True, blank=True)
    previews_used = models.PositiveSmallIntegerField(default=0)
    updated_by = models.ForeignKey(
        "identity.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )


class DailyInsight(BaseModel):
    """One day's digest for an organisation (ASK-DI-31). A preview is kept
    apart from the delivered digest of the same day."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        READY = "ready", "Ready"
        FAILED = "failed", "Failed"
        SKIPPED = "skipped", "Skipped"

    if TYPE_CHECKING:
        organisation_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="daily_insights",
    )
    date = models.DateField()
    preview = models.BooleanField(default=False)
    window_from = models.DateTimeField()
    window_to = models.DateTimeField()
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING
    )
    headline = models.CharField(max_length=300, blank=True)
    # The cards show figures only: no model, or out of credits (ASK-DI-50).
    explained = models.BooleanField(default=True)
    generated_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    run_cost_credits = models.PositiveIntegerField(default=0)
    error = models.TextField(blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "date", "preview"],
                name="uniq_daily_insight_per_day",
            ),
        ]


class InsightItem(BaseModel):
    """One card of a digest (ASK-DI-31)."""

    class Severity(models.TextChoices):
        HIGH = "high", "High"
        MEDIUM = "medium", "Medium"
        INFO = "info", "Info"

    if TYPE_CHECKING:
        insight_id: UUID

    insight = models.ForeignKey(
        DailyInsight, on_delete=models.CASCADE, related_name="items"
    )
    rank = models.PositiveSmallIntegerField()
    kind = models.CharField(max_length=40)
    severity = models.CharField(max_length=10, choices=Severity.choices)
    positive = models.BooleanField(default=False)
    headline = models.CharField(max_length=120)
    summary = models.TextField(blank=True)
    # [{text, evidence}] and [{text, question}]
    drivers = models.JSONField(default=list, blank=True)
    actions = models.JSONField(default=list, blank=True)
    # The detector's numbers: current, usual, change, the series for the trend.
    figures = models.JSONField(default=dict, blank=True)
    required_permissions = models.JSONField(default=list, blank=True)
    # The same finding on another day has the same fingerprint (novelty).
    fingerprint = models.CharField(max_length=200)
    useful_count = models.PositiveIntegerField(default=0)
    not_useful_count = models.PositiveIntegerField(default=0)

    class Meta(BaseModel.Meta):
        ordering = ["rank"]


class InsightFeedback(BaseModel):
    """A viewer's 👍 or 👎 on an insight card (ASK-INS-13)."""

    class Reason(models.TextChoices):
        NOT_USEFUL = "not_useful", "Not useful"
        WRONG = "wrong", "Wrong"
        ALREADY_KNEW = "already_knew", "Already knew"
        NOT_MY_AREA = "not_my_area", "Not my area"

    if TYPE_CHECKING:
        item_id: UUID

    item = models.ForeignKey(
        InsightItem, on_delete=models.CASCADE, related_name="feedback"
    )
    user = models.ForeignKey(
        "identity.User", on_delete=models.CASCADE, related_name="+"
    )
    useful = models.BooleanField()
    reason = models.CharField(max_length=20, choices=Reason.choices, blank=True)

    class Meta(BaseModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["item", "user"], name="uniq_insight_feedback_per_user"
            ),
        ]


class AssistantMemory(BaseModel):
    """Something a user asked Ask Kora to remember about them (AK11,
    ASK-ARCH-30): a preference, a fact about their work, or a name they use
    ("my team"). Private to the user; saved only when they said yes."""

    class Kind(models.TextChoices):
        PREFERENCE = "preference", "Preference"
        FACT = "fact", "Fact"
        ALIAS = "alias", "Name for something"

    if TYPE_CHECKING:
        organisation_id: UUID
        user_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="assistant_memories",
    )
    user = models.ForeignKey(
        "identity.User", on_delete=models.CASCADE, related_name="assistant_memories"
    )
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.FACT)
    text = models.CharField(max_length=300)
    # Records a name points at ([{type, id, label}]), checked again on use.
    refs = models.JSONField(default=list, blank=True)
    # The text's embedding, for ranking by relevance; empty without one.
    embedding = models.JSONField(default=list, blank=True)
    expires_at = models.DateTimeField()
    confirmed_at = models.DateTimeField()
    last_used_at = models.DateTimeField(null=True, blank=True)
    source_message = models.ForeignKey(
        AssistantMessage,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(
                fields=["organisation", "user", "expires_at"],
                name="assistant_memory_user_idx",
            ),
        ]


class AssistantVoiceSession(BaseModel):
    """One voice mode or dictation session: a LiveKit room with one person in
    it (AK15, AK16). The server times it, never the app, and charges credits
    for the time against the daily cap (ASK-VOICE-80, 81). No audio or text
    is kept."""

    class Mode(models.TextChoices):
        ASSISTANT = "assistant", "Voice mode"
        DICTATION = "dictation", "Dictation"

    if TYPE_CHECKING:
        organisation_id: UUID
        user_id: UUID

    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.CASCADE,
        related_name="assistant_voice_sessions",
    )
    user = models.ForeignKey(
        "identity.User",
        on_delete=models.CASCADE,
        related_name="assistant_voice_sessions",
    )
    room = models.CharField(max_length=80, unique=True)
    mode = models.CharField(max_length=20, choices=Mode.choices)
    # Set when the session is finished and charged.
    ended_at = models.DateTimeField(null=True, blank=True)
    seconds = models.PositiveIntegerField(default=0)
    credits = models.PositiveIntegerField(default=0)

    class Meta(BaseModel.Meta):
        indexes = [
            models.Index(fields=["user", "ended_at"]),
            models.Index(fields=["organisation", "created_at"]),
        ]
