"""Contact centre, queue and channel-connection API contracts."""

from uuid import UUID

from ninja import Schema
from pydantic import Field


class ContactCentreCreate(Schema):
    name: str = Field(min_length=1, max_length=150)
    timezone: str = Field(default="Africa/Lagos", max_length=64)


class ContactCentreRead(Schema):
    id: UUID
    name: str
    timezone: str
    is_active: bool


class QueueCreate(Schema):
    name: str = Field(min_length=1, max_length=150)
    routing_strategy: str = "round_robin"
    max_wait_seconds: int = Field(default=60, ge=0)


class QueueRead(Schema):
    id: UUID
    contact_centre_id: UUID
    name: str
    routing_strategy: str
    max_wait_seconds: int
    is_active: bool


class ChannelConnectionCreate(Schema):
    channel: str = "voice"
    provider: str = Field(min_length=1, max_length=80)
    provider_account_id: str = Field(min_length=1, max_length=200)
    inbound_number: str = Field(min_length=1, max_length=32)
    credential_reference: str = Field(min_length=1, max_length=255)


class VoiceChannelRead(Schema):
    """A number calls can be made from. Leaves out who provides it."""

    id: UUID
    phone_number: str
    status: str

    @staticmethod
    def resolve_phone_number(channel) -> str:
        return channel.inbound_number


class ChannelConnectionRead(Schema):
    id: UUID
    contact_centre_id: UUID
    channel: str
    provider: str
    provider_account_id: str
    inbound_number: str
    status: str
