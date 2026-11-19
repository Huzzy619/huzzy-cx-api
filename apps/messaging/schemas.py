"""Messaging API schemas."""

from uuid import UUID

from ninja import Schema


class MessagingChannelRead(Schema):
    id: UUID
    name: str
    channel_type: str
    provider_type: str
    status: str
    contact_centre_id: UUID
    phone_number_id: str = ""
    waba_id: str = ""
    display_address: str = ""
    outbound_url: str = ""
    webhook_url: str
    webhook_verify_token: str | None = None
    workflow_definition_id: UUID | None = None
    last_error: str = ""


class MessagingChannelOrchestrationPatch(Schema):
    workflow_definition_id: UUID | None = None
    clear_workflow: bool = False


class MetaConnectRequest(Schema):
    contact_centre_id: UUID
    phone_number_id: str
    access_token: str
    name: str = ""
    waba_id: str = ""
    display_address: str = ""


class GenericConnectRequest(Schema):
    contact_centre_id: UUID
    outbound_url: str
    name: str = ""
    access_token: str = ""
    signing_secret: str = ""
    verify_token: str = ""
    outbound_auth_header: str = ""
    inbound_path_map: dict = {}


class StubConnectRequest(Schema):
    contact_centre_id: UUID
    provider_type: str
    name: str = ""


class MessageTemplateRead(Schema):
    id: UUID
    channel_id: UUID
    name: str
    locale: str
    components: list = []
    status: str


class MessageTemplateCreate(Schema):
    name: str
    locale: str = "en"
    components: list = []


class MessageRead(Schema):
    id: UUID
    interaction_id: UUID
    direction: str
    body: str
    status: str
    provider_message_id: str = ""
    created_at: str | None = None


class DigitalReplyInput(Schema):
    interaction_id: UUID
    organisation_id: UUID
    correlation_id: str = ""
    body: str = ""
    idempotency_key: str = ""
    template_name: str | None = None


class DigitalEscalateInput(Schema):
    interaction_id: UUID
    organisation_id: UUID
    correlation_id: str = ""
    queue_id: UUID | None = None
    reason: str = ""


class DigitalTraceInput(Schema):
    interaction_id: UUID
    organisation_id: UUID
    correlation_id: str = ""
    trace: dict


class DigitalDecideInput(Schema):
    organisation_id: UUID
    body: str = ""
