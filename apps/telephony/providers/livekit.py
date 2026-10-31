"""LiveKit (SIP trunk -> room) telephony adapter.

This is the production-shaped path: a carrier delivers the call to a LiveKit SIP
trunk, LiveKit answers and places the caller in a room, and LiveKit webhooks
drive the platform's interaction lifecycle. The concrete carrier is decided
later; this adapter only depends on LiveKit's own webhook contract, so swapping
carriers does not change platform code.

Outbound calls are requested through LiveKit's SIP API. If credentials or a
host are not configured, the adapter reports ``unknown`` rather than guessing
that a call was placed.

LiveKit webhooks arrive as ``{"event": ..., "room": {...}, "participant": {...}}``
and are signed with an HS256 JWT (see ``apps.telephony.signatures``).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from typing import Any

import httpx
from django.conf import settings

from apps.telephony.ports import (
    CanonicalVoiceEvent,
    InboundCallInstructions,
    OutboundCallResult,
    ProviderCapabilities,
)
from apps.telephony.signatures import (
    SignatureError,
    verify_livekit_webhook,
)

# LiveKit event -> canonical event type. Events not listed here are ignored by
# the platform (they are still acknowledged idempotently).
_EVENT_MAP = {
    "room_started": "call.ringing",
    "participant_joined": "call.started",
    "participant_left": "call.ended",
    "room_finished": "call.ended",
}


class LiveKitTelephonyAdapter:
    provider_slug = "livekit"

    def __init__(self, *, api_key: str, api_secret: str) -> None:
        self._api_key = api_key
        self._api_secret = api_secret

    @classmethod
    def from_settings(cls) -> LiveKitTelephonyAdapter:
        return cls(
            api_key=settings.LIVEKIT_API_KEY,
            api_secret=settings.LIVEKIT_API_SECRET,
        )

    def verify_webhook(self, *, headers: dict[str, str], body: bytes) -> bool:
        token = _bearer_token(_get_header(headers, "authorization"))
        try:
            verify_livekit_webhook(
                token=token,
                body=body,
                api_secret=self._api_secret,
                leeway_seconds=settings.TELEPHONY_WEBHOOK_TOLERANCE_SECONDS,
            )
        except SignatureError:
            return False
        return True

    def parse_webhook(
        self, *, headers: dict[str, str], body: bytes
    ) -> list[CanonicalVoiceEvent]:
        import json

        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise ValueError("LiveKit webhook body is not an object.")

        event_name = payload.get("event", "")
        canonical_type = _EVENT_MAP.get(event_name)
        if canonical_type is None:
            return []

        room = payload.get("room") or {}
        participant = payload.get("participant") or {}

        # Only SIP participants represent a real inbound call; other
        # participants (the agent, observers) do not advance the lifecycle.
        if event_name == "participant_joined" and participant.get("kind") not in {
            None,
            "SIP",
        }:
            return []

        attributes = participant.get("attributes") or {}
        room_metadata = _metadata(room.get("metadata"))

        provider_call_id = (
            attributes.get("sip.callID")
            or participant.get("sid")
            or room.get("sid")
            or room.get("name")
            or ""
        )
        provider_connection_id = (
            room_metadata.get("provider_connection_id")
            or attributes.get("sip.trunkID")
            or attributes.get("sip.trunkPhoneNumber")
            or ""
        )
        if not provider_call_id or not provider_connection_id:
            return []

        return [
            CanonicalVoiceEvent(
                provider_connection_id=str(provider_connection_id),
                provider_call_id=str(provider_call_id),
                provider_event_id=str(payload.get("id") or provider_call_id),
                event_type=canonical_type,
                occurred_at=payload.get("createdAt") or None,
                from_number=attributes.get("sip.phoneNumber"),
                to_number=attributes.get("sip.trunkPhoneNumber"),
                raw_event=payload,
            )
        ]

    def build_inbound_instructions(
        self,
        *,
        call: CanonicalVoiceEvent,
        public_stream_url: str,
    ) -> InboundCallInstructions:
        # LiveKit dispatches an agent into the room via a dispatch rule; the
        # instruction records the room so the worker can be routed explicitly.
        return InboundCallInstructions(
            action="dispatch_agent",
            parameters={
                "room_name": call.provider_call_id,
                "agent_name": settings.VOICE_AGENT_NAME,
            },
        )

    def place_call(
        self,
        *,
        connection,
        target_number: str,
        metadata: dict | None = None,
    ) -> OutboundCallResult:
        if not self._api_key or not self._api_secret:
            return OutboundCallResult(
                status="unknown",
                target_number=target_number,
                error_code="not_configured",
                error_message="LiveKit outbound is not configured for this deployment.",
            )
        host = getattr(settings, "LIVEKIT_HOST", "") or ""
        if not host:
            return OutboundCallResult(
                status="unknown",
                target_number=target_number,
                error_code="not_configured",
                error_message="LIVEKIT_HOST is not configured for outbound calls.",
            )

        metadata = metadata or {}
        trunk_id = str(
            metadata.get("sip_trunk_id")
            or getattr(connection, "provider_account_id", "")
        )
        from_number = str(
            metadata.get("caller_id")
            or getattr(connection, "inbound_number", "")
        )
        if not trunk_id:
            return OutboundCallResult(
                status="rejected",
                target_number=target_number,
                error_code="missing_sip_trunk",
                error_message="No SIP trunk is configured for this connection.",
            )

        token = _api_token(self._api_key, self._api_secret)
        payload = {
            "sip_trunk_id": trunk_id,
            "from": from_number,
            "to": target_number,
            "room_config": {
                "name": f"outbound-{int(time.time())}",
                "empty_timeout": 300,
            },
            "metadata": _json_string(
                {
                    "provider_connection_id": getattr(
                        connection, "provider_account_id", ""
                    ),
                }
            ),
        }

        try:
            response = httpx.post(
                f"{host.rstrip('/')}/v1/sip/outbound/call",
                json=payload,
                headers={"Authorization": f"Bearer {token}"},
                timeout=float(getattr(settings, "LIVEKIT_API_TIMEOUT", 5.0)),
            )
        except httpx.HTTPError as exc:
            return OutboundCallResult(
                status="unknown",
                target_number=target_number,
                error_code="transport_error",
                error_message=f"{type(exc).__name__}: {exc}",
            )

        if response.status_code >= 400:
            body = _safe_text(response)
            return OutboundCallResult(
                status="rejected",
                target_number=target_number,
                error_code="provider_rejected",
                error_message=body[:500],
                raw={"status_code": response.status_code},
            )

        data = _as_dict(response.content)
        call_id = str(
            (data.get("sip_call") or {}).get("id")
            or (data.get("sipCall") or {}).get("id")
            or data.get("call_id")
            or ""
        )
        if not call_id:
            return OutboundCallResult(
                status="unknown",
                target_number=target_number,
                error_code="missing_call_id",
                error_message="Provider accepted the dial but returned no call id.",
                raw=data,
            )
        return OutboundCallResult(
            status="accepted",
            provider_call_id=call_id,
            provider_connection_id=getattr(
                connection, "provider_account_id", ""
            ),
            target_number=target_number,
            raw=data,
        )

    def cancel_call(
        self,
        *,
        connection,
        provider_call_id: str,
        reason: str = "",
    ) -> OutboundCallResult:
        if not self._api_key or not self._api_secret:
            return OutboundCallResult(
                status="unknown",
                provider_call_id=provider_call_id,
                error_code="not_configured",
                error_message="LiveKit outbound is not configured for this deployment.",
            )
        host = getattr(settings, "LIVEKIT_HOST", "") or ""
        if not host:
            return OutboundCallResult(
                status="unknown",
                provider_call_id=provider_call_id,
                error_code="not_configured",
                error_message="LIVEKIT_HOST is not configured for outbound calls.",
            )
        token = _api_token(self._api_key, self._api_secret)
        try:
            response = httpx.post(
                f"{host.rstrip('/')}/v1/sip/outbound/call/{provider_call_id}/cancel",
                json={},
                headers={"Authorization": f"Bearer {token}"},
                timeout=float(getattr(settings, "LIVEKIT_API_TIMEOUT", 5.0)),
            )
        except httpx.HTTPError as exc:
            return OutboundCallResult(
                status="unknown",
                provider_call_id=provider_call_id,
                error_code="transport_error",
                error_message=f"{type(exc).__name__}: {exc}",
            )
        if response.status_code >= 400:
            return OutboundCallResult(
                status="unknown",
                provider_call_id=provider_call_id,
                error_code="provider_rejected",
                error_message=_safe_text(response)[:500],
                raw={"status_code": response.status_code},
            )
        return OutboundCallResult(
            status="accepted",
            provider_call_id=provider_call_id,
            provider_connection_id=getattr(
                connection, "provider_account_id", ""
            ),
        )

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            inbound_voice=True,
            bidirectional_audio_stream=True,
            stream_audio_format="pcm_16",
            stream_transport="websocket",
            transfer=True,
            recording_access=True,
            recording_webhook=True,
            outbound_calls=True,
        )


def _api_token(api_key: str, api_secret: str) -> str:
    """Build a short-lived HS256 JWT for the LiveKit server API."""
    header = _b64url_encode(
        _json_bytes({"alg": "HS256", "typ": "JWT"})
    )
    now = int(time.time())
    claims = {
        "api_key": api_key,
        "exp": now + 120,
        "nbf": now - 10,
        "video": {
            "roomCreate": True,
            "roomJoin": True,
            "roomAdmin": True,
        },
    }
    payload = _b64url_encode(_json_bytes(claims))
    signing_input = f"{header}.{payload}"
    signature = _b64url_encode(
        hmac.new(
            api_secret.encode(), signing_input.encode(), hashlib.sha256
        ).digest()
    )
    return f"{signing_input}.{signature}"


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _json_bytes(value: dict) -> bytes:
    import json

    return json.dumps(value, separators=(",", ":")).encode()


def _json_string(value: dict) -> str:
    return _json_bytes(value).decode()


def _as_dict(content: bytes) -> dict[str, Any]:
    import json

    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _safe_text(response: httpx.Response) -> str:
    try:
        return response.text
    except Exception:  # noqa: BLE001
        return ""


def _metadata(raw: Any) -> dict[str, Any]:
    import json

    if not isinstance(raw, str) or not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _get_header(headers: dict[str, str], name: str) -> str | None:
    for key, value in headers.items():
        if key.lower() == name:
            return value
    return None


def _bearer_token(value: str | None) -> str:
    if not value:
        return ""
    parts = value.split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return value.strip()
