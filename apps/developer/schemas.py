"""Developer API schemas."""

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


class WebhookEndpointRead(Schema):
    id: str
    url: str
    description: str
    # Empty means every event.
    event_types: list[str]
    disabled: bool
    created_at: datetime | None = None


class WebhookEndpointCreate(Schema):
    url: str
    description: str = ""
    event_types: list[str] = []


class WebhookEndpointUpdate(Schema):
    url: str | None = None
    description: str | None = None
    event_types: list[str] | None = None
    disabled: bool | None = None


class WebhookSecretRead(Schema):
    secret: str


class WebhookTestInput(Schema):
    event_type: str


class WebhookTestSent(Schema):
    message_id: str


class WebhookDeliveryRead(Schema):
    id: str
    message_id: str
    event_type: str
    status: str
    response_status_code: int
    response_duration_ms: int
    attempted_at: datetime | None = None


class WebhookHealthRead(Schema):
    status: str
    configured: bool
    endpoint_id: str = ""
    last_event_type: str = ""
    last_failure_at: datetime | None = None
    last_disabled_at: datetime | None = None
    last_message: str = ""
