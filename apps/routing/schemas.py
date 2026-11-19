"""Routing request/response schemas."""

from uuid import UUID

from ninja import Schema


class EscalateInput(Schema):
    voice_session_id: UUID
    queue_id: UUID | None = None
    reason: str = ""


class EscalateOutput(Schema):
    status: str
    queue_id: UUID | None = None
    assignment_id: UUID | None = None
    agent_id: UUID | None = None
    overflow_action: str = ""
    fallback_message: str = ""
