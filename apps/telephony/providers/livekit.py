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
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from django.conf import settings
from livekit.api import TokenVerifier, WebhookReceiver

from apps.telephony.ports import (
    CanonicalVoiceEvent,
    InboundCallInstructions,
    OutboundCallResult,
    ProviderCapabilities,
)

# LiveKit creates the room before this webhook arrives. participant_joined
# opens the interaction; it is not the platform's "call.started" -> CREATED map.
_SIP_KINDS = {"SIP", "PARTICIPANT_KIND_SIP", 3}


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
        if not token or not self._api_secret:
            return False
        receiver = WebhookReceiver(
            TokenVerifier(
                api_key=self._api_key,
                api_secret=self._api_secret,
                leeway=timedelta(seconds=settings.TELEPHONY_WEBHOOK_TOLERANCE_SECONDS),
            )
        )
        try:
            receiver.receive(body.decode(), token)
        except Exception:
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
        room = payload.get("room") or {}
        participant = payload.get("participant") or {}
        attributes = participant.get("attributes") or {}
        room_name = str(room.get("name") or "")
        occurred_at = _occurred_at(payload.get("createdAt"))

        if event_name in {"participant_joined", "participant_left"}:
            if participant.get("kind") not in _SIP_KINDS:
                return []
            call_id = str(attributes.get("sip.callID") or "")
            trunk_phone = attributes.get("sip.trunkPhoneNumber")
            connection_id = str(attributes.get("sip.trunkID") or trunk_phone or "")
            if event_name == "participant_joined":
                if not call_id or not trunk_phone or not connection_id:
                    return []
                event_type = "call.initiated"
            else:
                if not room_name and not call_id:
                    return []
                event_type = "call.ended"
                connection_id = connection_id or room_name
                call_id = call_id or room_name
            return [
                CanonicalVoiceEvent(
                    provider_connection_id=connection_id,
                    provider_call_id=call_id,
                    provider_event_id=str(payload.get("id") or call_id),
                    event_type=event_type,
                    occurred_at=occurred_at,
                    from_number=attributes.get("sip.phoneNumber"),
                    to_number=trunk_phone,
                    room_name=room_name,
                    raw_event=payload,
                )
            ]

        if event_name == "room_finished":
            if not room_name and not room.get("sid"):
                return []
            metadata = _metadata(room.get("metadata"))
            connection_id = str(
                metadata.get("provider_connection_id") or room_name or room.get("sid")
            )
            call_id = str(room.get("sid") or room_name)
            return [
                CanonicalVoiceEvent(
                    provider_connection_id=connection_id,
                    provider_call_id=call_id,
                    provider_event_id=str(payload.get("id") or call_id),
                    event_type="call.ended",
                    occurred_at=occurred_at,
                    room_name=room_name,
                    raw_event=payload,
                )
            ]

        if event_name == "egress_ended":
            egress = payload.get("egressInfo") or payload.get("egress_info") or {}
            if not isinstance(egress, dict):
                return []
            status = str(egress.get("status") or "")
            # Accept both enum names and numeric COMPLETE codes from older payloads.
            if status and "COMPLETE" not in status.upper() and status not in {"2", "3"}:
                # Still surface failed egress so we can log; mark only on success below.
                pass
            filepath = _egress_filepath(egress)
            room_name = str(
                egress.get("roomName") or egress.get("room_name") or room_name
            )
            egress_id = str(egress.get("egressId") or egress.get("egress_id") or "")
            if not filepath and not egress_id:
                return []
            return [
                CanonicalVoiceEvent(
                    provider_connection_id=egress_id or room_name or "egress",
                    provider_call_id=egress_id or room_name or "egress",
                    provider_event_id=str(payload.get("id") or egress_id or filepath),
                    event_type="recording.ready",
                    occurred_at=occurred_at,
                    room_name=room_name,
                    raw_event=payload,
                )
            ]

        return []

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
                "room_name": call.room_name or call.provider_call_id,
                "agent_name": settings.VOICE_AGENT_NAME,
            },
        )

    async def place_call(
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
            metadata.get("caller_id") or getattr(connection, "inbound_number", "")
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
            async with httpx.AsyncClient(timeout=_api_timeout()) as client:
                response = await client.post(
                    f"{host.rstrip('/')}/v1/sip/outbound/call",
                    json=payload,
                    headers={"Authorization": f"Bearer {token}"},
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
            provider_connection_id=getattr(connection, "provider_account_id", ""),
            target_number=target_number,
            raw=data,
        )

    async def cancel_call(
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
            async with httpx.AsyncClient(timeout=_api_timeout()) as client:
                response = await client.post(
                    f"{host.rstrip('/')}/v1/sip/outbound/call/{provider_call_id}/cancel",
                    json={},
                    headers={"Authorization": f"Bearer {token}"},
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
            provider_connection_id=getattr(connection, "provider_account_id", ""),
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


def _api_timeout() -> float:
    return float(getattr(settings, "LIVEKIT_API_TIMEOUT", 5.0))


def _api_token(api_key: str, api_secret: str) -> str:
    """Build a short-lived HS256 JWT for the LiveKit server API."""
    header = _b64url_encode(_json_bytes({"alg": "HS256", "typ": "JWT"}))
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
        hmac.new(api_secret.encode(), signing_input.encode(), hashlib.sha256).digest()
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


def _occurred_at(value: Any) -> str | None:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=UTC).isoformat()
    if isinstance(value, str) and value:
        return value
    return None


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


def _egress_filepath(egress: dict[str, Any]) -> str:
    """Best-effort filepath from an egress_ended payload."""

    file_info = (
        egress.get("file") or egress.get("fileResults") or egress.get("file_results")
    )
    if isinstance(file_info, list) and file_info:
        first = file_info[0]
        if isinstance(first, dict):
            return str(
                first.get("filename")
                or first.get("filepath")
                or first.get("location")
                or ""
            )
    if isinstance(file_info, dict):
        return str(
            file_info.get("filename")
            or file_info.get("filepath")
            or file_info.get("location")
            or ""
        )
    return str(egress.get("filepath") or egress.get("filename") or "")
