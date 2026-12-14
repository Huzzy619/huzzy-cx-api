"""Ask Kora records: threads, a message projection, and one row per run.

The LangGraph checkpoint is the source of truth for a conversation
(ASK-DEC-10). These tables hold what the checkpoint can't answer cheaply:
who owns a thread, the thread list, searchable text, and what each run cost.
"""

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
