"""Voice agent simulation session start."""

import uuid
from dataclasses import dataclass

from asgiref.sync import sync_to_async
from django.conf import settings

from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.phone import require_phone
from apps.contact_centres.models import ChannelConnection
from apps.routing.bridge import mint_room_token
from apps.telephony.services.livekit.control import get_livekit_control
from apps.telephony.services.livekit.media_plane import SELF_HOSTED, media_plane
from apps.voice_agents.models import VoiceAgent, VoiceAgentVersion
from apps.voice_agents.provider_catalog import DEFAULT_LANGUAGE
from apps.voice_agents.services.sessions.initialisation import _parse_config


def _simulation_channel_connection(*, voice_agent: VoiceAgent) -> ChannelConnection:
    """Reuse an active voice channel, or create a sim-only connection."""

    existing = (
        ChannelConnection.objects.filter(
            organisation_id=voice_agent.organisation_id,
            contact_centre_id=voice_agent.contact_centre_id,
            channel=ChannelConnection.Channel.VOICE,
            status=ChannelConnection.Status.ACTIVE,
        )
        .order_by("created_at")
        .first()
    )
    if existing is not None:
        return existing

    account_id = f"sim-{voice_agent.contact_centre_id}"
    connection, _ = ChannelConnection.objects.get_or_create(
        provider="livekit",
        provider_account_id=account_id,
        inbound_number="simulation",
        defaults={
            "organisation_id": voice_agent.organisation_id,
            "contact_centre_id": voice_agent.contact_centre_id,
            "channel": ChannelConnection.Channel.VOICE,
            "credential_reference": "",
            "status": ChannelConnection.Status.ACTIVE,
        },
    )

    return connection


def resolve_version_for_simulation(
    *, voice_agent: VoiceAgent, version_id=None
) -> VoiceAgentVersion:
    """Sync helper — safe inside ``@atomic_core`` and via ``sync_to_async``."""

    if version_id is not None:
        version = voice_agent.versions.filter(id=version_id).first()
        if version is None:
            raise NotFoundError("Voice agent version not found.")

        return version

    if voice_agent.active_version_id:
        active = voice_agent.active_version
        if active is None:
            raise ValidationError("Active voice agent version is missing.")

        return active

    draft = (
        voice_agent.versions.exclude(status=VoiceAgentVersion.Status.ARCHIVED)
        .order_by("-version")
        .first()
    )
    if draft is None:
        raise ValidationError("Save a version before starting a simulation.")

    return draft


@dataclass(frozen=True)
class SimulationSessionStart:
    token: str
    room_name: str
    media_url: str
    voice_agent_version_id: uuid.UUID
    provider_call_id: str


def _prepare_simulation_sync(
    *, voice_agent_id, version_id=None
) -> tuple[VoiceAgentVersion, ChannelConnection]:
    voice_agent = VoiceAgent.objects.select_related("active_version").get(
        pk=voice_agent_id
    )
    version = resolve_version_for_simulation(
        voice_agent=voice_agent, version_id=version_id
    )
    _parse_config(version.config)
    connection = _simulation_channel_connection(voice_agent=voice_agent)

    return version, connection


async def _prepare_simulation(
    *, voice_agent_id, version_id=None
) -> tuple[VoiceAgentVersion, ChannelConnection]:
    """Load version + channel for a sim — no transaction (may get_or_create)."""

    return await sync_to_async(_prepare_simulation_sync, thread_sensitive=True)(
        voice_agent_id=voice_agent_id, version_id=version_id
    )


async def start_simulation_session(
    *,
    voice_agent: VoiceAgent,
    version_id=None,
    actor_identity: str = "designer",
    caller_number: str = "",
    call_name: str = "",
    demo: dict | None = None,
) -> SimulationSessionStart:
    """Dispatch the voice worker into a browser test room (Murya-style).

    The home page demo names its calls (``call_name``) and passes ``demo``: the
    voices the visitor may switch between and the longest the call may run.
    """

    control = get_livekit_control()
    if control is None:
        raise ValidationError("Test calls are not set up for this workspace yet.")

    caller = ""

    if caller_number.strip():
        caller = require_phone(
            caller_number, "caller_number must be a phone number with country code."
        )

    version, connection = await _prepare_simulation(
        voice_agent_id=voice_agent.pk, version_id=version_id
    )
    call_id = call_name or f"sim-{uuid.uuid4()}"
    room_name = call_name or f"sim-{voice_agent.id}-{uuid.uuid4().hex[:8]}"
    agent_name = settings.VOICE_AGENT_NAME

    metadata = {
        "organisation_id": str(voice_agent.organisation_id),
        "voice_agent_id": str(voice_agent.id),
        "voice_agent_version_id": str(version.id),
        "provider_connection_id": connection.provider_account_id,
        "provider_call_id": call_id,
        "room_name": room_name,
        "preview": True,
        "simulation": True,
        "direction": "interactive",
        "language": version.config.get("language") or DEFAULT_LANGUAGE,
    }

    if caller:
        metadata["caller_number"] = caller
    if demo:
        metadata["demo"] = demo

    await control.create_agent_dispatch(
        room_name=room_name,
        agent_name=agent_name,
        metadata=metadata,
    )

    plane = media_plane(SELF_HOSTED)
    token = mint_room_token(
        plane=plane,
        room_name=room_name,
        identity=actor_identity[:64] or "designer",
        publish=True,
    )

    media_url = plane.public_url or plane.url

    return SimulationSessionStart(
        token=token,
        room_name=room_name,
        media_url=media_url,
        voice_agent_version_id=version.id,
        provider_call_id=call_id,
    )
