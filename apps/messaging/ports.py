"""Messaging adapter protocol and canonical DTOs."""

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(slots=True)
class CanonicalInboundMessage:
    provider_message_id: str
    customer_key: str
    body: str = ""
    timestamp_ms: int | None = None
    media: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class CanonicalOutboundMessage:
    to: str
    body: str = ""
    template_name: str | None = None
    template_locale: str = "en"
    template_components: list[dict[str, Any]] = field(default_factory=list)
    idempotency_key: str = ""
    media_url: str | None = None
    # Desk attachments (M06): image | document, sent with ``body`` as the caption.
    media_kind: str | None = None
    media_id: str | None = None
    media_mime: str | None = None
    media_filename: str | None = None


@dataclass(slots=True)
class OutboundResult:
    provider_message_id: str
    status: str = "sent"
    raw: dict[str, Any] = field(default_factory=dict)


class MessagingAdapter(Protocol):
    provider_type: str

    def verify_handshake(
        self,
        *,
        mode: str,
        token: str,
        challenge: str,
        expected_token: str,
    ) -> str | None: ...

    def verify_signature(
        self,
        *,
        body: bytes,
        signature_header: str | None,
        secret: str,
    ) -> bool: ...

    def parse_inbound(
        self,
        *,
        payload: dict[str, Any],
        path_map: dict[str, str] | None = None,
    ) -> list[CanonicalInboundMessage]: ...

    async def send_outbound(
        self,
        *,
        message: CanonicalOutboundMessage,
        channel_config: dict[str, Any],
        access_token: str,
    ) -> OutboundResult: ...
