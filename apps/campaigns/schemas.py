"""Campaign and callback API contracts."""

from datetime import date, datetime, time
from typing import Annotated, Literal
from uuid import UUID

from ninja import Schema
from pydantic import Field

from apps.voice_agents.services.sessions.call_variables import MAX_VALUE, MAX_VARIABLES


class CampaignCreate(Schema):
    contact_centre_id: UUID
    channel_connection_id: UUID
    name: str = Field(min_length=1, max_length=150)
    voice_agent_id: UUID  # specialized AI agent that places campaign dials
    purpose: Literal["service", "operational", "collections"]
    description: str = ""
    workflow_definition_id: UUID | None = None
    scheduled_start: datetime | None = None
    scheduled_end: datetime | None = None
    contact_hours_start: time = time(9, 0)
    contact_hours_end: time = time(17, 0)
    max_calls_per_minute: int = Field(default=60, ge=1)
    max_concurrent_calls: int = Field(default=25, ge=1)
    attempt_cap: int = Field(default=3, ge=1, le=32767)
    retry_after_seconds: int = Field(default=300, ge=0)
    estimated_minutes_per_attempt: int = Field(default=3, ge=1, le=60)


class CampaignOrchestrationPatch(Schema):
    workflow_definition_id: UUID | None = None
    clear_workflow: bool = False


class CampaignRead(Schema):
    id: UUID
    contact_centre_id: UUID
    channel_connection_id: UUID
    voice_agent_id: UUID | None
    voice_agent_version_id: UUID | None
    workflow_definition_id: UUID | None = None
    name: str
    description: str
    purpose: str
    status: str
    scheduled_start: datetime | None
    scheduled_end: datetime | None
    contact_hours_start: time
    contact_hours_end: time
    max_calls_per_minute: int
    max_concurrent_calls: int
    attempt_cap: int
    retry_after_seconds: int
    estimated_minutes_per_attempt: int
    approved_at: datetime | None
    run_started_at: datetime | None
    run_finished_at: datetime | None
    pause_reason: str
    created_at: datetime


class CampaignContactImport(Schema):
    phone_number: str = Field(min_length=4, max_length=32)
    priority: int = Field(default=100, ge=1, le=32767)
    consent_ref: str = Field(min_length=1, max_length=255)
    consent_at: datetime
    consent_purpose: Literal["service", "operational", "collections"]
    time_zone: str = Field(min_length=1, max_length=64)


class AudienceImport(Schema):
    name: str = Field(min_length=1, max_length=120)
    source_reference: str = ""
    consent_attested: bool
    contacts: list[CampaignContactImport] = Field(default_factory=list)


class AudienceRead(Schema):
    id: UUID
    campaign_id: UUID
    name: str
    status: str
    source_reference: str
    consent_attested: bool
    consent_attested_by_id: UUID | None
    consent_attested_at: datetime | None
    total_contacts: int
    invalid_contacts: int


class CampaignContactRead(Schema):
    id: UUID
    campaign_id: UUID
    audience_id: UUID | None
    phone_number: str
    priority: int
    consent_ref: str
    consent_at: datetime | None
    consent_purpose: str
    time_zone: str
    status: str
    attempt_count: int
    last_attempt_at: datetime | None
    next_available_at: datetime | None
    finished_reason: str
    attributes: dict | None = None


class DialAttemptRead(Schema):
    id: UUID
    campaign_id: UUID | None
    campaign_contact_id: UUID | None
    callback_request_id: UUID | None
    interaction_id: UUID | None
    provider_call_id: str
    status: str
    attempt_number: int
    error_code: str
    error_message: str
    connected_at: datetime | None
    ended_at: datetime | None
    reconciled_at: datetime | None
    created_at: datetime


class CampaignMetricRead(Schema):
    id: UUID
    campaign_id: UUID
    period_start: date
    period_end: date | None
    dialed_count: int
    connected_count: int
    abandoned_count: int
    failed_count: int
    completed_count: int
    unknown_count: int
    opted_out_count: int


class CampaignReviewCheck(Schema):
    code: str
    label: str
    passed: bool
    blocking: bool
    message: str
    affected_contacts: int = 0


class CampaignPreviewRead(Schema):
    campaign_id: UUID
    status: str
    can_approve: bool
    total_contacts: int
    eligible_contacts: int
    blocked_contacts: int
    invalid_contacts: int
    checks: list[CampaignReviewCheck]
    expected_charge_credits: int
    retry_ceiling_credits: int
    rate_credits_per_connected_minute: int
    estimated_minutes_per_attempt: int
    pricing_status: Literal["provisional"]
    pricing_note: str


class ScheduleInput(Schema):
    scheduled_start: datetime | None = None
    scheduled_end: datetime | None = None


class PauseInput(Schema):
    reason: str = ""


class OptOutInput(Schema):
    phone_number: str = Field(min_length=4, max_length=32)
    reason: str = "customer_request"
    source: str = "api"


class SuppressionInput(Schema):
    phone_number: str = Field(min_length=4, max_length=32)
    reason: str = ""
    source: str = "api"
    expires_at: datetime | None = None


class SuppressionRead(Schema):
    id: UUID
    phone_number: str
    reason: str
    source: str
    is_active: bool
    expires_at: datetime | None
    created_at: datetime


VariableName = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")]
VariableValue = Annotated[str, Field(max_length=MAX_VALUE)]


class CallbackCreate(Schema):
    phone_number: str | None = Field(default=None, min_length=4, max_length=32)
    interaction_id: UUID | None = None
    channel_connection_id: UUID | None = None
    queue_id: UUID | None = None
    voice_agent_id: UUID | None = None
    callback_reason: str = ""
    preferred_at: datetime | None = None
    expires_at: datetime | None = None
    variables: dict[VariableName, VariableValue] = Field(
        default_factory=dict, max_length=MAX_VARIABLES
    )


class CallbackCancel(Schema):
    reason: str = ""


class CallbackRead(Schema):
    id: UUID
    interaction_id: UUID | None
    contact_centre_id: UUID
    channel_connection_id: UUID
    queue_id: UUID | None
    voice_agent_id: UUID | None
    phone_number: str
    callback_reason: str
    status: str
    preferred_at: datetime | None
    expires_at: datetime | None
    attempt_count: int
    last_attempt_at: datetime | None
    completed_at: datetime | None
    cancelled_at: datetime | None
    cancel_reason: str
    fail_reason: str
    created_at: datetime


class LimitsInput(Schema):
    contact_hours_start: time | None = None
    contact_hours_end: time | None = None
    max_calls_per_minute: int | None = Field(default=None, ge=1)
    max_concurrent_calls: int | None = Field(default=None, ge=1)


class ImportCommitInput(Schema):
    name: str = Field(default="", max_length=120)
    consent_attested: bool


class TestCallInput(Schema):
    phone_number: str = Field(min_length=4, max_length=32)


class ContactAddInput(Schema):
    """One contact typed in by hand; validated like a CSV row."""

    phone_number: str = Field(max_length=40)
    name: str = Field(default="", max_length=200)
    consent_ref: str = Field(default="", max_length=255)
    consent_at: str = Field(default="", max_length=40)
    time_zone: str = Field(default="", max_length=64)
    consent_attested: bool = False
