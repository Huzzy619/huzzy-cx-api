"""API schemas for interactions.

Schemas are kept separate from ORM models so internal fields cannot leak into
public API contracts.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from ninja import Schema
from pydantic import Field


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
    capabilities: InteractionCapabilities = InteractionCapabilities()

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


class TranscriptRead(Schema):
    id: UUID
    format: str
    status: str
    word_count: int
    retention_due_at: datetime | None = None
    text: str = ""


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
