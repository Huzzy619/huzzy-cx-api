"""Request and response shapes for connecting outside apps over MCP."""

from datetime import datetime
from uuid import UUID

from ninja import Schema
from pydantic import Field


class SignInRequestIn(Schema):
    response_type: str = Field(max_length=20)
    client_id: str = Field(max_length=100)
    redirect_uri: str = Field(max_length=500)
    state: str = Field(max_length=500)
    code_challenge: str = Field(max_length=128)
    code_challenge_method: str = Field(max_length=10)


class SignInCheckOut(Schema):
    enabled: bool
    can_read: list[str]
    can_draft: list[str]
    cancel_url: str


class SignInApprovedOut(Schema):
    redirect_to: str


class ConnectedAppOut(Schema):
    id: UUID
    name: str
    person: str
    is_mine: bool
    connected_at: datetime
    last_used_at: datetime | None


class ConnectedAppsOut(Schema):
    enabled: bool
    can_manage: bool
    server_url: str
    apps: list[ConnectedAppOut]


class ConnectedAppsIn(Schema):
    enabled: bool
