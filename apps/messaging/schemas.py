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
    # The agent chosen for this channel; empty follows the contact centre's.
    voice_agent_id: UUID | None = None
    # Who answers now when no workflow does; empty when nobody will.
    answering_agent_id: UUID | None = None
    answering_agent_name: str = ""
    last_error: str = ""


class MessagingChannelOrchestrationPatch(Schema):
    workflow_definition_id: UUID | None = None
    clear_workflow: bool = False
    voice_agent_id: UUID | None = None
    clear_agent: bool = False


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


class ConversationInput(Schema):
    interaction_id: UUID
    organisation_id: UUID
    correlation_id: str = ""


class TurnInput(ConversationInput):
    turn_key: str


class CloseInput(ConversationInput):
    reason: str = "idle"
