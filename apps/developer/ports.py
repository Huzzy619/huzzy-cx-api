"""Outbound webhook dispatch contract.

Svix is the delivery provider (signing, retries, endpoint management, the
customer-facing App Portal). Only the Django/Celery side talks to it; the voice
worker never imports Svix.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from apps.common.exceptions import KoraError


class SvixNotConfiguredError(KoraError):
    """Raised when outbound webhooks are used without a Svix token."""

    code = "svix_not_configured"
    http_status = 503


@dataclass(frozen=True)
class SentMessage:
    """Result of a ``message.create`` call."""

    message_id: str
    event_id: str | None = None


@dataclass(frozen=True)
class PortalSession:
    """Short-lived App Portal session. Never carries the Svix server token."""

    url: str
    expires_in_seconds: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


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

    def portal_session(
        self, *, app_uid: str, expiry_seconds: int = 3600
    ) -> PortalSession:
        """Mint a short-lived embeddable App Portal URL."""
        ...

    def ensure_event_types(self, event_types: Iterable[Any]) -> list[str]:
        """Upsert catalog event types in the provider environment."""
        ...
