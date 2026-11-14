"""Developer API schemas."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from ninja import Field, Schema


class APIKeyRead(Schema):
    id: UUID
    name: str
    key_prefix: str
    environment: str
    scopes: list[str]
    is_active: bool
    expires_at: datetime | None = None
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None
    created_at: datetime


class APIKeyCreateInput(Schema):
    name: str = Field(..., min_length=1, max_length=100)
    scopes: list[str]
    environment: str = Field("live", pattern="^(live|test)$")
    expires_at: datetime | None = None


class APIKeyCreated(APIKeyRead):
    """Returned once on creation. ``secret`` is never retrievable again."""

    secret: str


class ScopeRead(Schema):
    name: str
    group: str
    description: str


class WebhookEventRead(Schema):
    name: str
    group: str
    description: str


class WebhookEventCatalog(Schema):
    events: list[WebhookEventRead]


class PortalSessionRead(Schema):
    url: str
    expires_in_seconds: int


class WebhookHealthRead(Schema):
    status: str
    configured: bool
    endpoint_id: str = ""
    last_event_type: str = ""
    last_failure_at: datetime | None = None
    last_disabled_at: datetime | None = None
    last_message: str = ""
