"""Telephony API schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from ninja import Schema
from pydantic import Field


class SipTrunkCreate(Schema):
    contact_centre_id: UUID
    name: str
    numbers: list[str] = []
    allowed_addresses: list[str] = []
    auth_username: str = ""
    auth_password: str = ""
    # Optional outbound leg, for agents that dial out (campaigns, test calls).
    # The address is the provider's SIP host, e.g. sip.example.com or
    # sip.example.com:5060; the credentials are what the provider gave you.
    outbound_address: str = Field(default="", max_length=255)
    outbound_transport: Literal["tcp", "udp", "tls"] = "tcp"
    outbound_auth_username: str = ""
    outbound_auth_password: str = ""


class DidSummary(Schema):
    id: UUID
    e164: str
    status: str
    voice_agent_version_id: UUID | None = None
    workflow_definition_id: UUID | None = None


class SipTrunkRead(Schema):
    id: UUID
    name: str
    status: str
    # "sip" for a carrier trunk, "twilio" for a connected Twilio account.
    provider: str = "sip"
    twilio_trunk_sid: str = ""
    twilio_termination_uri: str = ""
    connection_status: str = ""
    last_error: str = ""
    sip_uri: str = ""
    dids: list[str]
    did_records: list[DidSummary] = []


class DidBind(Schema):
    e164: str
    voice_agent_version_id: UUID | None = None
    workflow_definition_id: UUID | None = None
    auth_password: str = ""


class DidRead(Schema):
    id: UUID
    e164: str
    status: str
    trunk_id: UUID
    voice_agent_version_id: UUID | None = None
    workflow_definition_id: UUID | None = None


class DidOrchestrationPatch(Schema):
    voice_agent_version_id: UUID | None = None
    workflow_definition_id: UUID | None = None
    clear_workflow: bool = False


class TwilioConnectRequest(Schema):
    contact_centre_id: UUID
    account_sid: str
    auth_token: str
    name: str = ""
    phone_number_sids: list[str] = []
    e164_numbers: list[str] = []


class TwilioNumbersRequest(Schema):
    account_sid: str
    auth_token: str


class TwilioNumberRead(Schema):
    sid: str
    e164: str
    friendly_name: str = ""


class WhatsAppConnectRequest(Schema):
    contact_centre_id: UUID
    whatsapp_phone_number_id: str
    access_token: str
    name: str = ""
    display_e164: str = ""
    cloud_api_version: str = "26.0"
    voice_agent_name: str = ""


class WhatsAppConnectionRead(Schema):
    id: UUID
    name: str
    status: str
    whatsapp_phone_number_id: str
    display_e164: str = ""
    cloud_api_version: str = "26.0"
    voice_agent_name: str = ""
    webhook_url: str = ""
    webhook_verify_token: str | None = None
    connector_available: bool = False
    last_error: str = ""


class WhatsAppConnectorStatus(Schema):
    available: bool


class CallPhoneOption(Schema):
    id: UUID
    # Masked for customers; the full number stays on the server.
    label: str
    # Why this number can't be called; empty when it can.
    blocked_reason: str = ""


class CallFromOption(Schema):
    id: UUID
    number: str
    label: str


class DirectCallOptionsOut(Schema):
    name: str
    phones: list[CallPhoneOption]
    from_numbers: list[CallFromOption]


class DirectCallStart(Schema):
    """One of ``customer_id`` and ``contact_id``."""

    # Made by the browser per press of Call, so a repeat opens no second call.
    request_id: UUID
    from_number_id: UUID
    customer_id: UUID | None = None
    contact_id: UUID | None = None
    phone_id: UUID | None = None


DirectCallStage = Literal[
    "ringing", "live", "wrap_up", "ended", "busy", "no_answer", "failed", "cancelled"
]


class DirectCallOut(Schema):
    id: UUID
    name: str
    phone_label: str
    customer_id: UUID | None = None
    stage: DirectCallStage
    answered_at: datetime | None = None
    ended_at: datetime | None = None
    # Only while the call is ringing or live.
    media_url: str = ""
    token: str = ""


class ActiveDirectCallOut(Schema):
    call: DirectCallOut | None = None


class DirectCallWrapUp(Schema):
    code: str = Field(min_length=1, max_length=80)
    notes: str = Field(default="", max_length=5000)
