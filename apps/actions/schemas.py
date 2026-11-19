"""Action request/response schemas."""

from uuid import UUID

from ninja import Schema


class SubmitIn(Schema):
    interaction_id: UUID
    code: str
    amount: str
    payload: dict = {}
    initiated_by: str = "user"


class ActionIn(Schema):
    request_id: UUID
    organisation_id: UUID
    correlation_id: str = ""
    reason: str = "signal"
