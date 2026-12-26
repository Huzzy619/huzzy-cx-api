"""Action request/response schemas."""

from datetime import datetime
from decimal import Decimal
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
    # The short reference an AI agent reads out to the customer.
    reference: str = ""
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
    # desk, workflow or ask_kora (a step of someone's Ask Kora plan).
    origin: str = "desk"
    # For an Ask Kora plan step: the change, in plain words.
    change: str = ""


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


# --- High-risk action definitions ---------------------------------------------


class TierIn(Schema):
    max_amount: Decimal | None = None  # None: every amount above the others
    roles: list[str] = Field(min_length=1)


class DefinitionCreate(Schema):
    code: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9_.-]*$")
    maximum_amount: Decimal = Field(gt=0)
    tiers: list[TierIn] = Field(min_length=1)
    currency: str = Field(default="NGN", min_length=3, max_length=3)
    requires_verified_customer: bool = True
    allow_ai_initiation: bool = False
    approval_sla_hours: int = Field(default=24, ge=1, le=720)
    compensate_api_ref: str = Field(default="", max_length=255)
    input_schema: dict = Field(default_factory=dict)
    is_active: bool = True


class DefinitionUpdate(Schema):
    maximum_amount: Decimal | None = Field(default=None, gt=0)
    tiers: list[TierIn] | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    requires_verified_customer: bool | None = None
    allow_ai_initiation: bool | None = None
    approval_sla_hours: int | None = Field(default=None, ge=1, le=720)
    compensate_api_ref: str | None = Field(default=None, max_length=255)
    input_schema: dict | None = None
    is_active: bool | None = None


class DefinitionOut(Schema):
    id: UUID
    code: str
    currency: str
    tiers: list[dict]
    maximum_amount: Decimal
    requires_verified_customer: bool
    allow_ai_initiation: bool
    approval_sla_hours: int
    compensate_api_ref: str
    input_schema: dict
    policy_version: int
    is_active: bool
