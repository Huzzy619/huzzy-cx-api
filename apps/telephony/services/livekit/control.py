"""LiveKit server API for trunk provisioning and per-call hooks.

Room names are chosen by the SIP dispatch rule. This client only attaches
metadata and starts recording after Django has an interaction id.
"""

import asyncio
import json

import aiohttp
from django.conf import settings
from livekit.api import LiveKitAPI, TwirpError
from livekit.protocol.agent_dispatch import (
    CreateAgentDispatchRequest,
    RoomAgentDispatch,
)
from livekit.protocol.connector_whatsapp import (
    AcceptWhatsAppCallRequest,
    DisconnectWhatsAppCallRequest,
)
from livekit.protocol.egress import (
    EncodedFileOutput,
    EncodedFileType,
    RoomCompositeEgressRequest,
    S3Upload,
)
from livekit.protocol.room import (
    DeleteRoomRequest,
    ListParticipantsRequest,
    ListRoomsRequest,
    RoomConfiguration,
    RoomParticipantIdentity,
    UpdateRoomMetadataRequest,
)
from livekit.protocol.sip import (
    CreateSIPDispatchRuleRequest,
    CreateSIPInboundTrunkRequest,
    CreateSIPOutboundTrunkRequest,
    DeleteSIPDispatchRuleRequest,
    DeleteSIPTrunkRequest,
    SIPDispatchRule,
    SIPDispatchRuleIndividual,
    SIPDispatchRuleInfo,
    SIPInboundTrunkInfo,
    SIPOutboundTrunkInfo,
    SIPTransport,
)

from apps.common.db import release_db_connection

ROOM_PREFIX = "call-"
_DISPATCH_ATTEMPTS = 3


def _never_received(exc: Exception) -> bool:
    """Safe to retry only when the server cannot have created the dispatch."""

    if isinstance(exc, aiohttp.ClientConnectorError):
        return True
    return isinstance(exc, TwirpError) and exc.code == "unavailable"


async def _ignore_missing(request) -> None:
    try:
        await request
    except TwirpError as exc:
        if exc.code != "not_found":
            raise


# Job metadata the worker recognises as "learn the call from the SIP caller".
SIP_RULE_METADATA = {"source": "sip_rule", "channel": "voice"}


def sip_dispatch_rule(*, name: str, trunk_ids: list[str]) -> SIPDispatchRuleInfo:
    """One room per call, with the agent dispatched by the rule itself.

    Dispatching from the rule means an inbound call gets an agent even when the
    platform's webhook is late or never arrives.
    """

    return SIPDispatchRuleInfo(
        name=name,
        trunk_ids=trunk_ids,
        rule=SIPDispatchRule(
            dispatch_rule_individual=SIPDispatchRuleIndividual(room_prefix=ROOM_PREFIX)
        ),
        room_config=RoomConfiguration(
            agents=[
                RoomAgentDispatch(
                    agent_name=settings.VOICE_AGENT_NAME,
                    metadata=json.dumps(SIP_RULE_METADATA, separators=(",", ":")),
                )
            ]
        ),
    )


def _trunk_info(
    *,
    name: str,
    numbers: list[str],
    allowed_addresses: list[str],
    auth_username: str,
    auth_password: str,
    trunk_id: str = "",
) -> SIPInboundTrunkInfo:
    return SIPInboundTrunkInfo(
        sip_trunk_id=trunk_id,
        name=name,
        numbers=numbers,
        allowed_addresses=allowed_addresses,
        auth_username=auth_username,
        auth_password=auth_password,
    )


class LiveKitControl:
    def __init__(self, *, url: str, api_key: str, api_secret: str) -> None:
        self.url = url
        self.api_key = api_key
        self.api_secret = api_secret

    @classmethod
    def from_settings(cls) -> LiveKitControl | None:
        url = settings.LIVEKIT_URL
        api_key = settings.LIVEKIT_API_KEY
        api_secret = settings.LIVEKIT_API_SECRET
        if not url or not api_key or not api_secret:
            return None

        return cls(url=url, api_key=api_key, api_secret=api_secret)

    @classmethod
    def from_cloud_settings(cls) -> LiveKitControl | None:
        """LiveKit Cloud project credentials for Connector APIs (WhatsApp)."""

        url = getattr(settings, "LIVEKIT_CLOUD_PROJECT_URL", "") or ""
        api_key = getattr(settings, "LIVEKIT_CLOUD_API_KEY", "") or ""
        api_secret = getattr(settings, "LIVEKIT_CLOUD_API_SECRET", "") or ""
        if not url or not api_key or not api_secret:
            return None

        return cls(url=url, api_key=api_key, api_secret=api_secret)

    async def provision_inbound(
        self,
        *,
        name: str,
        numbers: list[str],
        allowed_addresses: list[str],
        auth_username: str,
        auth_password: str,
    ) -> tuple[str, str]:
        async with _api(self) as lk:
            trunk = await lk.sip.create_inbound_trunk(
                CreateSIPInboundTrunkRequest(
                    trunk=_trunk_info(
                        name=name,
                        numbers=numbers,
                        allowed_addresses=allowed_addresses,
                        auth_username=auth_username,
                        auth_password=auth_password,
                    )
                )
            )

            rule = await lk.sip.create_dispatch_rule(
                CreateSIPDispatchRuleRequest(
                    dispatch_rule=sip_dispatch_rule(
                        name=f"{name}-dispatch",
                        trunk_ids=[trunk.sip_trunk_id],
                    )
                )
            )
            return trunk.sip_trunk_id, rule.sip_dispatch_rule_id

    async def update_dispatch_rule(
        self, rule_id: str, *, name: str, trunk_ids: list[str]
    ) -> None:
        async with _api(self) as lk:
            await lk.sip.update_dispatch_rule(
                rule_id, sip_dispatch_rule(name=name, trunk_ids=trunk_ids)
            )

    async def remove_sip(self, *, rule_id: str, trunk_ids: list[str]) -> None:
        """Delete a dispatch rule and its trunks so LiveKit stops answering.

        Something already deleted counts as done, so a failed attempt can be retried.
        """

        async with _api(self) as lk:
            if rule_id:
                await _ignore_missing(
                    lk.sip.delete_dispatch_rule(
                        DeleteSIPDispatchRuleRequest(sip_dispatch_rule_id=rule_id)
                    )
                )

            for trunk_id in filter(None, trunk_ids):
                await _ignore_missing(
                    lk.sip.delete_trunk(DeleteSIPTrunkRequest(sip_trunk_id=trunk_id))
                )

    async def set_inbound_allowed_addresses(
        self, trunk_id: str, addresses: list[str]
    ) -> None:
        async with _api(self) as lk:
            await lk.sip.update_inbound_trunk_fields(
                trunk_id, allowed_addresses=addresses
            )

    async def add_inbound_number(
        self,
        *,
        trunk_id: str,
        name: str,
        numbers: list[str],
        allowed_addresses: list[str],
        auth_username: str,
        auth_password: str,
    ) -> None:
        async with _api(self) as lk:
            await lk.sip.update_inbound_trunk(
                trunk_id,
                _trunk_info(
                    name=name,
                    numbers=numbers,
                    allowed_addresses=allowed_addresses,
                    auth_username=auth_username,
                    auth_password=auth_password,
                    trunk_id=trunk_id,
                ),
            )

    async def set_room_metadata(self, *, room_name: str, metadata: dict) -> None:
        async with _api(self) as lk:
            await lk.room.update_room_metadata(
                UpdateRoomMetadataRequest(
                    room=room_name,
                    metadata=json.dumps(metadata, separators=(",", ":")),
                )
            )

    async def create_agent_dispatch(
        self,
        *,
        room_name: str,
        agent_name: str,
        metadata: dict,
    ) -> None:
        request = CreateAgentDispatchRequest(
            agent_name=agent_name,
            room=room_name,
            metadata=json.dumps(metadata, separators=(",", ":")),
        )
        for attempt in range(1, _DISPATCH_ATTEMPTS + 1):
            try:
                async with _api(self) as lk:
                    await lk.agent_dispatch.create_dispatch(request)
                return
            except Exception as exc:
                if attempt == _DISPATCH_ATTEMPTS or not _never_received(exc):
                    raise
                await asyncio.sleep(0.5 * attempt)

    async def existing_rooms(self, names: list[str]) -> set[str]:
        if not names:
            return set()
        async with _api(self) as lk:
            listed = await lk.room.list_rooms(ListRoomsRequest(names=names))
            return {room.name for room in listed.rooms}

    async def list_participants(self, room_name: str) -> list[dict]:
        async with _api(self) as lk:
            listed = await lk.room.list_participants(
                ListParticipantsRequest(room=room_name)
            )
            return [
                {"identity": row.identity, "kind": row.kind}
                for row in listed.participants
            ]

    async def remove_participant(self, room_name: str, identity: str) -> None:
        async with _api(self) as lk:
            await lk.room.remove_participant(
                RoomParticipantIdentity(room=room_name, identity=identity)
            )

    async def delete_room(self, room_name: str) -> None:
        async with _api(self) as lk:
            await lk.room.delete_room(DeleteRoomRequest(room=room_name))

    async def start_audio_egress(
        self, *, room_name: str, interaction_id: str, s3_endpoint: str
    ) -> str:
        from apps.interactions.services.transcripts.artifacts import (
            recording_object_key,
            s3_path_style,
            s3_region,
        )

        async with _api(self) as lk:
            info = await lk.egress.start_room_composite_egress(
                RoomCompositeEgressRequest(
                    room_name=room_name,
                    audio_only=True,
                    file_outputs=[
                        EncodedFileOutput(
                            file_type=EncodedFileType.OGG,
                            filepath=recording_object_key(interaction_id),
                            s3=S3Upload(
                                access_key=settings.AWS_ACCESS_KEY_ID,
                                secret=settings.AWS_SECRET_ACCESS_KEY,
                                region=s3_region(),
                                endpoint=s3_endpoint,
                                bucket=settings.RECORDINGS_BUCKET,
                                force_path_style=s3_path_style(),
                            ),
                        )
                    ],
                )
            )
            return info.egress_id

    async def create_outbound_trunk(
        self,
        *,
        name: str,
        address: str,
        numbers: list[str],
        auth_username: str,
        auth_password: str,
        transport: str,
    ) -> str:
        transport_enum = SIPTransport.SIP_TRANSPORT_TCP
        lowered = transport.lower()
        if lowered == "udp":
            transport_enum = SIPTransport.SIP_TRANSPORT_UDP
        elif lowered == "tls":
            transport_enum = SIPTransport.SIP_TRANSPORT_TLS

        async with _api(self) as lk:
            trunk = await lk.sip.create_outbound_trunk(
                CreateSIPOutboundTrunkRequest(
                    trunk=SIPOutboundTrunkInfo(
                        name=name,
                        address=address,
                        numbers=numbers,
                        auth_username=auth_username,
                        auth_password=auth_password,
                        transport=transport_enum,
                    )
                )
            )
            return trunk.sip_trunk_id

    async def accept_whatsapp_call(
        self,
        *,
        whatsapp_phone_number_id: str,
        whatsapp_api_key: str,
        whatsapp_cloud_api_version: str,
        whatsapp_call_id: str,
        sdp_type: str,
        sdp: str,
        room_name: str,
        agent_name: str,
        agent_metadata: dict | None = None,
    ) -> object:
        from livekit.protocol.agent_dispatch import RoomAgentDispatch
        from livekit.protocol.rtc import SessionDescription

        meta = json.dumps(agent_metadata or {}, separators=(",", ":"))

        async with _api(self) as lk:
            return await lk.connector.accept_whatsapp_call(
                AcceptWhatsAppCallRequest(
                    whatsapp_phone_number_id=whatsapp_phone_number_id,
                    whatsapp_api_key=whatsapp_api_key,
                    whatsapp_cloud_api_version=whatsapp_cloud_api_version,
                    whatsapp_call_id=whatsapp_call_id,
                    sdp=SessionDescription(type=sdp_type, sdp=sdp),
                    room_name=room_name,
                    agents=[
                        RoomAgentDispatch(
                            agent_name=agent_name,
                            metadata=meta,
                        )
                    ],
                )
            )

    async def disconnect_whatsapp_call(
        self,
        *,
        whatsapp_call_id: str,
        whatsapp_api_key: str = "",
        user_initiated: bool = True,
    ) -> object:

        reasons = DisconnectWhatsAppCallRequest.DisconnectReason
        reason = (
            reasons.USER_INITIATED if user_initiated else reasons.BUSINESS_INITIATED
        )

        async with _api(self) as lk:
            return await lk.connector.disconnect_whatsapp_call(
                DisconnectWhatsAppCallRequest(
                    whatsapp_call_id=whatsapp_call_id,
                    whatsapp_api_key=whatsapp_api_key,
                    disconnect_reason=reason,
                )
            )


class _api:
    def __init__(self, control: LiveKitControl) -> None:
        self._control = control
        self._client: LiveKitAPI | None = None

    async def __aenter__(self) -> LiveKitAPI:
        await release_db_connection()

        self._client = LiveKitAPI(
            self._control.url,
            self._control.api_key,
            self._control.api_secret,
        )
        return self._client

    async def __aexit__(self, *exc: object) -> None:
        if self._client is not None:
            await self._client.aclose()


def get_livekit_control() -> LiveKitControl | None:
    return LiveKitControl.from_settings()


def get_livekit_cloud_control() -> LiveKitControl | None:
    return LiveKitControl.from_cloud_settings()


def livekit_sip_uri() -> str:
    return (getattr(settings, "LIVEKIT_SIP_URI", "") or "").strip()


def whatsapp_connector_configured() -> bool:
    return LiveKitControl.from_cloud_settings() is not None
