"""Stub adapters for providers not yet implemented this sprint."""

from __future__ import annotations

from typing import Any

from apps.common.exceptions import ValidationError
from apps.messaging.ports import (
    CanonicalInboundMessage,
    CanonicalOutboundMessage,
    OutboundResult,
)


class StubMessagingAdapter:
    """Refuses connect / send; used for Instagram, Discord, TikTok."""

    def __init__(self, provider_type: str, label: str) -> None:
        self.provider_type = provider_type
        self.label = label

    def verify_handshake(
        self,
        *,
        mode: str,
        token: str,
        challenge: str,
        expected_token: str,
    ) -> str | None:
        raise ValidationError(f"{self.label} messaging is coming soon.")

    def verify_signature(
        self,
        *,
        body: bytes,
        signature_header: str | None,
        secret: str,
    ) -> bool:
        return False

    def parse_inbound(
        self,
        *,
        payload: dict[str, Any],
        path_map: dict[str, str] | None = None,
    ) -> list[CanonicalInboundMessage]:
        raise ValidationError(f"{self.label} messaging is coming soon.")

    async def send_outbound(
        self,
        *,
        message: CanonicalOutboundMessage,
        channel_config: dict[str, Any],
        access_token: str,
    ) -> OutboundResult:
        raise ValidationError(f"{self.label} messaging is coming soon.")
