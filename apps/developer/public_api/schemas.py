"""Shapes for public endpoints whose view returns a plain dict, or whose
declared response also serves the console.

They exist for the docs only: the views do not use them. ``test_public_openapi``
checks each example against its schema.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from ninja import Schema

from apps.voice_agents.schemas import PublicVoiceAgentRead


class VoiceAgentPage(Schema):
    items: list[PublicVoiceAgentRead]
    count: int
    page: int
    page_size: int


class InteractionExportRow(Schema):
    id: UUID
    channel: str
    status: str
    is_simulation: bool
    disposition_code: str
    duration_seconds: int | None
    started_at: str
    ended_at: str
    voice_agent_version_id: str


class InteractionExport(Schema):
    format: str
    count: int
    rows: list[InteractionExportRow]


class CampaignTimeZone(Schema):
    time_zone: str
    contacts: int
    local_time: str | None
    in_window: bool


class CampaignEstimate(Schema):
    campaign_id: UUID
    eligible_contacts: int
    total_contacts: int
    minutes_per_attempt: int
    attempt_cap: int
    credits_per_connected_minute: int
    naira_per_credit: str
    expected_credits: int
    ceiling_credits: int
    expected_ngn: str
    ceiling_ngn: str
    contact_hours_start: str
    contact_hours_end: str
    max_calls_per_minute: int
    max_concurrent_calls: int
    windows: list[CampaignTimeZone]
    pricing_status: str
    pricing_note: str


class OutcomeCount(Schema):
    code: str
    count: int


class StatusCount(Schema):
    status: str
    count: int


class CampaignFunnel(Schema):
    campaign_id: UUID
    status: str
    contacts: int
    dialled: int
    reached: int
    completed: int
    resolved: int
    attempts: int
    by_disposition: list[OutcomeCount]
    by_status: list[StatusCount]
    updated_at: datetime


class ContactAttempt(Schema):
    id: UUID
    attempt_number: int
    status: str
    error_code: str
    error_message: str
    interaction_id: UUID | None
    disposition: str
    connected_at: datetime | None
    ended_at: datetime | None
    created_at: datetime


class CampaignContactDetail(Schema):
    id: UUID
    phone_number: str
    name: str
    attributes: dict[str, Any]
    consent_ref: str
    consent_at: datetime | None
    time_zone: str
    status: str
    attempt_count: int
    finished_reason: str
    next_available_at: datetime | None
    attempts: list[ContactAttempt]


class Rate(Schema):
    key: str
    label: str
    unit: str
    credits: int
    note: str


class RateCard(Schema):
    currency: str
    credit_price: float
    rates: list[Rate]


RESPONSES: dict[str, type[Schema]] = {
    "exportInteractions": InteractionExport,
    "listVoiceAgents": VoiceAgentPage,
    "getVoiceAgent": PublicVoiceAgentRead,
    "estimateCampaign": CampaignEstimate,
    "getCampaignFunnel": CampaignFunnel,
    "getCampaignContact": CampaignContactDetail,
    "getRateCard": RateCard,
}
