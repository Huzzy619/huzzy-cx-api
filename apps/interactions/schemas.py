"""API schemas for interactions.

Schemas are kept separate from ORM models so internal fields cannot leak into
public API contracts.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from ninja import Schema
from pydantic import Field

from apps.interactions.origin import is_direct_call


class QueueSummary(Schema):
    id: UUID
    name: str


class CustomerSummary(Schema):
    id: UUID
    display_name: str


class InteractionCapabilities(Schema):
    hold: bool = False
    transfer: bool = False
    recording_available: bool = False


class InteractionRead(Schema):
    id: UUID
    channel: str
    direction: str
    status: str
    queue: QueueSummary | None = None
    customer: CustomerSummary | None = None
    started_at: datetime | None = None
    answered_at: datetime | None = None
    ended_at: datetime | None = None
    disposition_code: str = ""
    ai_enrichment_status: str
    is_simulation: bool = False
    # Sample data (ACT-32): shown with a Sample badge, never counted as real.
    is_sample: bool = False
    # Direct calls only: who in the workspace placed it, and who they called.
    placed_by: str = ""
    contact_name: str = ""
    capabilities: InteractionCapabilities = InteractionCapabilities()

    @staticmethod
    def resolve_placed_by(obj) -> str:
        return obj.metadata.get("placed_by", "") if is_direct_call(obj) else ""

    @staticmethod
    def resolve_contact_name(obj) -> str:
        return obj.metadata.get("name", "") if is_direct_call(obj) else ""

    @staticmethod
    def resolve_is_sample(obj) -> bool:
        meta = getattr(obj, "metadata", None) or {}
        return bool(meta.get("is_sample")) if isinstance(meta, dict) else False


class DispositionInput(Schema):
    code: str = Field(min_length=1, max_length=80)
    notes: str = Field(default="", max_length=4000)


class QualityNoteInput(Schema):
    body: str = Field(min_length=1, max_length=4000)


class QualityAckInput(Schema):
    decision: Literal["acknowledged", "disputed"]
    note: str = Field(default="", max_length=4000)


class TransferInput(Schema):
    queue_id: UUID
    # Warm transfers brief the next person; cold ones go without a briefing (INT-21).
    mode: Literal["warm", "cold"] = "cold"
    handover_note: str = Field(default="", max_length=2000)


class RejectAssignmentInput(Schema):
    reason: str = Field(default="", max_length=255)


class RecordingRead(Schema):
    id: UUID
    status: str
    storage_kind: str
    duration_seconds: int | None = None
    started_at: datetime | None = None
    retention_due_at: datetime | None = None


class RecordingPlaybackRead(Schema):
    recording_id: UUID
    url: str
    expires_in: int = 900
    content_type: str = "audio/ogg"


class TranscriptTurn(Schema):
    role: Literal["assistant", "agent", "user"]
    text: str
    # Seconds since the recording (or, without one, the call) started.
    at_seconds: float | None = None
    interrupted: bool = False


class TranscriptRead(Schema):
    id: UUID
    format: str
    status: str
    word_count: int
    retention_due_at: datetime | None = None
    text: str = ""
    turns: list[TranscriptTurn] = []


class InteractionSummaryRead(Schema):
    interaction_id: UUID
    version: int
    status: str
    review_status: str
    summary: str = ""
    executive_summary: str = ""
    primary_intent: str = ""
    issue_category: str = ""
    disposition_draft: str = ""
    structured_outcome: dict = {}
    model_name: str = ""
    ai_enrichment_status: str = ""
    session_usage: dict = {}


class ErrorResponse(Schema):
    code: str
    message: str


class InteractionCreateIn(Schema):
    channel: str
    direction: str
    customer_ref: str = ""
    assigned_user_id: UUID | None = None
    metadata: dict = {}


class InteractionEventIn(Schema):
    event_type: str
    payload: dict = {}
    actor: str = ""


class InteractionStatusIn(Schema):
    status: str


class InteractionCreatedOut(Schema):
    id: UUID
    status: str
    correlation_id: str
    organisation_id: UUID
    channel: str
    direction: str


class SignalIn(Schema):
    payload: dict = {}


class UpdateIn(Schema):
    text: str = ""


class PostcallIn(Schema):
    interaction_id: UUID
    organisation_id: UUID
    correlation_id: str = ""


# --- Replay (research/mobile M05, MOB-BE-01) -----------------------------------

TimelineKind = Literal[
    "started",
    "answered",
    "ai",
    "tool",
    "offered",
    "accepted",
    "declined",
    "event",
    "intervention",
    "ended",
]


class TimelineItemOut(Schema):
    kind: TimelineKind
    at: datetime | None
    # Milliseconds from the conversation start: one axis for replay and audio.
    at_ms: int | None
    text: str
    provenance: str
    payload: dict = {}
    order: int | None = None


class TimelineOut(Schema):
    items: list[TimelineItemOut]


class InteractionToolOut(Schema):
    id: UUID
    tool_name: str
    status: str
    raw_status: str
    error_code: str | None = ""
    result: dict | list | str | None = None
    created_at: datetime


class QualityEvaluationOut(Schema):
    id: UUID
    interaction_id: UUID
    rubric_key: str
    total_score: float | None
    score_breakdown: dict
    status: str
    created_at: datetime
    graded_at: datetime | None
    channel: str
    customer_name: str
    interaction_started_at: datetime | None
    evidence: list | dict
    failure_reason: str
    model_name: str
    reviewer_notes: list
    agent_ack: str
    dispute_note: str
    acked_at: datetime | None
    can_acknowledge: bool


class QualityRetryOut(Schema):
    queued: bool
