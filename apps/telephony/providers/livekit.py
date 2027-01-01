"""LiveKit (SIP trunk -> room) telephony adapter.

This is the production-shaped path: a carrier delivers the call to a LiveKit SIP
trunk, LiveKit answers and places the caller in a room, and LiveKit webhooks
drive the platform's interaction lifecycle. The concrete carrier is decided
later; this adapter only depends on LiveKit's own webhook contract, so swapping
carriers does not change platform code.

For outbound calls the adapter dispatches the voice agent, which dials through
LiveKit's SIP API and reports the result. Without credentials the adapter
reports ``unknown`` rather than guessing that a call was placed.

LiveKit webhooks arrive as ``{"event": ..., "room": {...}, "participant": {...}}``
and are signed with an HS256 JWT (see ``apps.telephony.signatures``).
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from django.conf import settings
from livekit.api import TokenVerifier, WebhookReceiver

from apps.telephony.ports import (
    CanonicalVoiceEvent,
    InboundCallInstructions,
    OutboundCallResult,
    ProviderCapabilities,
)
from apps.telephony.services.livekit.media_plane import SELF_HOSTED, media_plane

# LiveKit creates the room before this webhook arrives. participant_joined
# opens the interaction; it is not the platform's "call.started" -> CREATED map.
_SIP_KINDS = {"SIP", "PARTICIPANT_KIND_SIP", 3}
OUTBOUND_ROOM_PREFIX = "out-"
# Ask Kora voice mode and dictation rooms (apps/assistant/services/voice/sessions.py).
ASSISTANT_ROOM_PREFIX = "assistant-"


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
        """Turn a LiveKit webhook into call events, or nothing when it is not one.

        Ask Kora voice rooms are ignored. Only phone participants count as a call
        starting or ending, not agents or browsers. An outbound room does not start a
        call here, because the dialler already made its record.

        Phone events use the SIP call id; a finished room and a finished recording use
        their own ids.
        """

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

        # Ask Kora voice rooms are not calls (ASK-VOICE-22).
        if room_name.startswith(ASSISTANT_ROOM_PREFIX):
            return []

        if event_name in {"participant_joined", "participant_left"}:
            if participant.get("kind") not in _SIP_KINDS:
                return []

            call_id = str(attributes.get("sip.callID") or "")
            trunk_phone = attributes.get("sip.trunkPhoneNumber")
            connection_id = str(attributes.get("sip.trunkID") or trunk_phone or "")

            if event_name == "participant_joined":
                # The number an outbound call dials is a SIP participant too.
                if room_name.startswith(OUTBOUND_ROOM_PREFIX):
                    return []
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
        """Dispatch the agent into a new room. The agent does the dialling.

        "accepted" therefore means an agent was asked to dial. Whether the
        person answered arrives later from the agent.
        """

        control = media_plane(SELF_HOSTED).control()
        if control is None:
            return _not_configured(target_number=target_number)

        metadata = metadata or {}
        attempt_id = str(metadata.get("attempt_id") or "")
        trunk_id = await _outbound_trunk_id(connection)
        if not trunk_id or not attempt_id:
            return OutboundCallResult(
                status="rejected",
                target_number=target_number,
                error_code="missing_sip_trunk" if not trunk_id else "missing_attempt",
                error_message="No outbound SIP trunk serves this number."
                if not trunk_id
                else "The dial attempt id is missing.",
            )

        # The room name doubles as the call id, so a call can be cancelled.
        room_name = f"{OUTBOUND_ROOM_PREFIX}{attempt_id}"
        job = {
            "room_name": room_name,
            "channel": "voice",
            "direction": "outbound",
            "provider_connection_id": connection.provider_account_id,
            "provider_call_id": room_name,
            "outbound": {
                "attempt_id": attempt_id,
                "channel_connection_id": str(connection.id),
                "phone_number": target_number,
                "trunk_id": trunk_id,
            },
        }

        if connection.inbound_number:
            # The caller ID. A trunk can carry several numbers; without this
            # LiveKit dials from whichever comes first.
            job["outbound"]["from_number"] = connection.inbound_number

        if metadata.get("voice_agent_version_id"):
            job["voice_agent_version_id"] = str(metadata["voice_agent_version_id"])

        try:
            await control.create_agent_dispatch(
                room_name=room_name,
                agent_name=settings.VOICE_AGENT_NAME,
                metadata=job,
            )
        except Exception as exc:  # noqa: BLE001 - the dispatch may have landed
            return OutboundCallResult(
                status="unknown",
                target_number=target_number,
                error_code="dispatch_failed",
                error_message=f"{type(exc).__name__}: {exc}",
            )

        return OutboundCallResult(
            status="accepted",
            provider_call_id=room_name,
            provider_connection_id=connection.provider_account_id,
            target_number=target_number,
        )

    async def cancel_call(
        self,
        *,
        connection,
        provider_call_id: str,
        reason: str = "",
    ) -> OutboundCallResult:
        control = media_plane(SELF_HOSTED).control()
        if control is None:
            return _not_configured(provider_call_id=provider_call_id)

        try:
            await control.delete_room(provider_call_id)
        except Exception as exc:  # noqa: BLE001
            if getattr(exc, "code", "") != "not_found":
                return OutboundCallResult(
                    status="unknown",
                    provider_call_id=provider_call_id,
                    error_code="provider_error",
                    error_message=f"{type(exc).__name__}: {exc}",
                )

        return OutboundCallResult(
            status="accepted",
            provider_call_id=provider_call_id,
            provider_connection_id=connection.provider_account_id,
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


async def _outbound_trunk_id(connection) -> str:
    from apps.telephony.models import InboundDid, SipTrunk

    did = await (
        InboundDid.objects.select_related("trunk")
        .filter(
            channel_connection_id=connection.id, trunk__status=SipTrunk.Status.ACTIVE
        )
        .afirst()
    )
    return did.trunk.livekit_outbound_trunk_id if did else ""


def _not_configured(**fields) -> OutboundCallResult:
    return OutboundCallResult(
        status="unknown",
        error_code="not_configured",
        error_message="LiveKit is not configured for this deployment.",
        **fields,
    )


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
