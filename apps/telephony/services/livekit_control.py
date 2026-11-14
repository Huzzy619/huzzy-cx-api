"""LiveKit server API for trunk provisioning and per-call hooks.

Room names are chosen by the SIP dispatch rule. This client only attaches
metadata and starts recording after Django has an interaction id.
"""

from __future__ import annotations

import json

from django.conf import settings
from livekit.api import LiveKitAPI
from livekit.protocol.agent_dispatch import CreateAgentDispatchRequest
from livekit.protocol.egress import (
    EncodedFileOutput,
    EncodedFileType,
    RoomCompositeEgressRequest,
    S3Upload,
)
from livekit.protocol.room import UpdateRoomMetadataRequest
from livekit.protocol.sip import (
    CreateSIPDispatchRuleRequest,
    CreateSIPInboundTrunkRequest,
    CreateSIPOutboundTrunkRequest,
    SIPDispatchRule,
    SIPDispatchRuleIndividual,
    SIPDispatchRuleInfo,
    SIPInboundTrunkInfo,
    SIPOutboundTrunkInfo,
    SIPTransport,
)

ROOM_PREFIX = "call-"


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
                    dispatch_rule=SIPDispatchRuleInfo(
                        name=f"{name}-dispatch",
                        trunk_ids=[trunk.sip_trunk_id],
                        rule=SIPDispatchRule(
                            dispatch_rule_individual=SIPDispatchRuleIndividual(
                                room_prefix=ROOM_PREFIX,
                            )
                        ),
                    )
                )
            )
            return trunk.sip_trunk_id, rule.sip_dispatch_rule_id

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
        async with _api(self) as lk:
            await lk.agent_dispatch.create_dispatch(
                CreateAgentDispatchRequest(
                    agent_name=agent_name,
                    room=room_name,
                    metadata=json.dumps(metadata, separators=(",", ":")),
                )
            )

    async def start_audio_egress(self, *, room_name: str, interaction_id: str) -> str:
        async with _api(self) as lk:
            info = await lk.egress.start_room_composite_egress(
                RoomCompositeEgressRequest(
                    room_name=room_name,
                    audio_only=True,
                    file_outputs=[
                        EncodedFileOutput(
                            file_type=EncodedFileType.OGG,
                            filepath=f"recordings/{interaction_id}.ogg",
                            s3=S3Upload(
                                access_key=settings.AWS_ACCESS_KEY_ID,
                                secret=settings.AWS_SECRET_ACCESS_KEY,
                                region="us-east-1",
                                endpoint=settings.AWS_S3_ENDPOINT_URL,
                                bucket=settings.RECORDINGS_BUCKET,
                                force_path_style=True,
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
        from livekit import api as lk_api
        from livekit.protocol.agent_dispatch import RoomAgentDispatch
        from livekit.protocol.rtc import SessionDescription

        meta = json.dumps(agent_metadata or {}, separators=(",", ":"))
        async with _api(self) as lk:
            return await lk.connector.accept_whatsapp_call(
                lk_api.AcceptWhatsAppCallRequest(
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

    async def connect_whatsapp_call(
        self,
        *,
        whatsapp_call_id: str,
        sdp_type: str,
        sdp: str,
    ) -> object:
        from livekit import api as lk_api
        from livekit.protocol.rtc import SessionDescription

        async with _api(self) as lk:
            return await lk.connector.connect_whatsapp_call(
                lk_api.ConnectWhatsAppCallRequest(
                    whatsapp_call_id=whatsapp_call_id,
                    sdp=SessionDescription(type=sdp_type, sdp=sdp),
                )
            )

    async def disconnect_whatsapp_call(
        self,
        *,
        whatsapp_call_id: str,
        whatsapp_api_key: str = "",
        user_initiated: bool = True,
    ) -> object:
        from livekit import api as lk_api

        reasons = lk_api.DisconnectWhatsAppCallRequest.DisconnectReason
        reason = (
            reasons.USER_INITIATED if user_initiated else reasons.BUSINESS_INITIATED
        )
        async with _api(self) as lk:
            return await lk.connector.disconnect_whatsapp_call(
                lk_api.DisconnectWhatsAppCallRequest(
                    whatsapp_call_id=whatsapp_call_id,
                    whatsapp_api_key=whatsapp_api_key,
                    disconnect_reason=reason,
                )
            )

    async def dial_whatsapp_call(
        self,
        *,
        whatsapp_phone_number_id: str,
        whatsapp_to_phone_number: str,
        whatsapp_api_key: str,
        whatsapp_cloud_api_version: str,
        room_name: str,
        agent_name: str,
    ) -> object:
        from livekit import api as lk_api
        from livekit.protocol.agent_dispatch import RoomAgentDispatch

        async with _api(self) as lk:
            return await lk.connector.dial_whatsapp_call(
                lk_api.DialWhatsAppCallRequest(
                    whatsapp_phone_number_id=whatsapp_phone_number_id,
                    whatsapp_to_phone_number=whatsapp_to_phone_number,
                    whatsapp_api_key=whatsapp_api_key,
                    whatsapp_cloud_api_version=whatsapp_cloud_api_version,
                    room_name=room_name,
                    agents=[RoomAgentDispatch(agent_name=agent_name)],
                )
            )


class _api:
    def __init__(self, control: LiveKitControl) -> None:
        self._control = control
        self._client: LiveKitAPI | None = None

    async def __aenter__(self) -> LiveKitAPI:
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
