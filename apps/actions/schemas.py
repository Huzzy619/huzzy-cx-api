"""Action request/response schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from ninja import Schema
from pydantic import Field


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


# --- Approvals (typed for the phone, M10 MOB-BE-51) ----------------------------------


class DecideIn(Schema):
    """Optional body for approve / reject. The web sends none."""

    reason: str = Field(default="", max_length=500)
    # True when the phone rejects straight from the notification.
    from_notification: bool = False


class DecisionOut(Schema):
    approver_id: str
    approver_name: str
    role: str
    decision: str
    decided_at: datetime | None = None
    reason: str = ""
    channel: str = "web"
    step_up_method: str = ""


class ApprovalSummaryOut(Schema):
    id: str
    code: str
    status: str
    amount: str
    currency: str
    interaction_id: str
    created_at: datetime
    # When the approval window closes (created + the policy's SLA hours).
    expires_at: datetime | None = None
    initiated_by: str
    initiator_user_id: str | None = None
    initiator_name: str = ""
    customer_name: str = ""
    required_roles: list[str] = []
    # Whether the caller can decide this request now.
    awaiting_me: bool = False


class ApprovalDetailOut(ApprovalSummaryOut):
    policy_version: int | None = None
    customer_verified: bool = False
    # The reason given with the request; the AI wrote it if initiated_by is ai_agent.
    request_reason: str = ""
    conversation_summary: str = ""
    channel: str = ""
    decisions: list[DecisionOut] = []


class DecisionResultOut(Schema):
    id: str
    status: str


ApprovalFilter = Literal["pending", "decided", "all"]
