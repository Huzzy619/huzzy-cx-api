"""Outbound webhook dispatch contract.

The delivery provider signs, retries and stores endpoints. Customers manage
their endpoints through our own API and screens, never the provider's portal,
so nothing they see names the provider. Only the Django/Celery side talks to
it; the voice worker never imports it.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable

from apps.common.exceptions import KoraError


class SvixNotConfiguredError(KoraError):
    """Raised when outbound webhooks are used without provider credentials."""

    code = "webhooks_not_configured"
    http_status = 503


class WebhookEndpointNotFoundError(KoraError):
    code = "webhook_endpoint_not_found"
    http_status = 404


class WebhookRejectedError(KoraError):
    """The provider refused a change, e.g. an unreachable or invalid URL."""

    code = "webhook_rejected"
    http_status = 400


DeliveryStatus = Literal["succeeded", "pending", "failed", "sending", "cancelled"]


@dataclass(frozen=True)
class WebhookEndpoint:
    id: str
    url: str
    description: str
    # Empty means the endpoint receives every event.
    event_types: list[str]
    disabled: bool
    created_at: datetime | None = None


@dataclass(frozen=True)
class WebhookDelivery:
    """One attempt to deliver one message to one endpoint."""

    id: str
    message_id: str
    event_type: str
    status: DeliveryStatus
    response_status_code: int
    attempted_at: datetime | None
    response_duration_ms: int = 0


@dataclass(frozen=True)
class SentMessage:
    """Result of a ``message.create`` call."""

    message_id: str
    event_id: str | None = None


@runtime_checkable
class WebhookDispatcher(Protocol):
    """What the platform needs from a webhook delivery provider."""

    def ensure_application(self, *, uid: str, name: str) -> str:
        """Idempotently create the per-organisation application; returns its id."""

        ...

    def create_message(
        self,
        *,
        app_uid: str,
        event_type: str,
        payload: dict[str, Any],
        event_id: str,
        idempotency_key: str,
    ) -> SentMessage:
        """Send one message. Must be safe to repeat with the same idempotency key."""

        ...

    def list_endpoints(self, *, app_uid: str) -> list[WebhookEndpoint]: ...

    def create_endpoint(
        self, *, app_uid: str, url: str, description: str, event_types: list[str]
    ) -> WebhookEndpoint: ...

    def update_endpoint(
        self, *, app_uid: str, endpoint_id: str, changes: dict[str, Any]
    ) -> WebhookEndpoint:
        """Apply only the given fields: url, description, event_types, disabled."""

        ...

    def delete_endpoint(self, *, app_uid: str, endpoint_id: str) -> None: ...

    def endpoint_secret(self, *, app_uid: str, endpoint_id: str) -> str:
        """The signing secret customers use to verify our signatures."""

        ...

    def rotate_endpoint_secret(self, *, app_uid: str, endpoint_id: str) -> str: ...

    def send_test_event(
        self, *, app_uid: str, endpoint_id: str, event_type: str
    ) -> str:
        """Send an example of ``event_type`` to one endpoint; returns the message id."""

        ...

    def list_deliveries(
        self, *, app_uid: str, endpoint_id: str, limit: int = 50
    ) -> list[WebhookDelivery]: ...

    def retry_delivery(
        self, *, app_uid: str, endpoint_id: str, message_id: str
    ) -> None: ...

    def ensure_event_types(self, event_types: Iterable[Any]) -> list[str]:
        """Upsert catalog event types in the provider environment."""

        ...
