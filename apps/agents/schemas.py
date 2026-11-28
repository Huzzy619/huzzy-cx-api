"""Agent presence and workspace request/response schemas."""

from ninja import Schema
from pydantic import Field


class PresenceStatusInput(Schema):
    status: str
    ttl_seconds: int | None = Field(default=None, ge=10, le=600)


class PresenceRead(Schema):
    status: str
    active_interactions: int
    within_capacity: bool
    ttl_seconds: int


class PresenceInput(Schema):
    ttl_seconds: int = 30


class RejectInput(Schema):
    reason: str = ""


class WrapUpInput(Schema):
    code: str
    notes: str = ""


class InterventionInput(Schema):
    """Supervisor intervention mode (S26): monitor | whisper | barge | takeover."""

    mode: str
