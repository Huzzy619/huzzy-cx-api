"""What the public demo routes take and return."""

from uuid import UUID

from ninja import Schema
from pydantic import Field


class DemoAgentRead(Schema):
    slug: str
    name: str
    business: str
    description: str
    suggestions: list[str]
    voice: str


class DemoAgentsRead(Schema):
    # Empty when the demo is off or cannot take calls.
    agents: list[DemoAgentRead]
    max_call_seconds: int


class DemoVoiceRead(Schema):
    id: str
    name: str
    character: str


class StartDemoCallInput(Schema):
    voice: str = Field(default="", max_length=40)


class StartDemoCallOutput(Schema):
    call_id: UUID
    # Needed to end the call, so nobody can end someone else's.
    end_token: str
    media_url: str
    room_token: str
    max_call_seconds: int


class EndDemoCallInput(Schema):
    end_token: str = Field(min_length=1, max_length=128)
