"""Telephony API schemas."""

from uuid import UUID

from ninja import Schema


class SipTrunkCreate(Schema):
    contact_centre_id: UUID
    name: str
    numbers: list[str] = []
    allowed_addresses: list[str] = []
    auth_username: str = ""
    auth_password: str = ""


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
    provider: str = "livekit"
    livekit_trunk_id: str
    livekit_outbound_trunk_id: str = ""
    livekit_dispatch_rule_id: str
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


class TransferRequest(Schema):
    destination: str


class TransferResult(Schema):
    status: str
    destination: str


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
