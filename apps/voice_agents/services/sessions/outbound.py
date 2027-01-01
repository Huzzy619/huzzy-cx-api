"""Open the session of an outbound call before the agent dials."""

from uuid import UUID

from apps.campaigns.models import DialAttempt
from apps.common.exceptions import NotFoundError
from apps.contact_centres.models import ChannelConnection
from apps.interactions.models import Interaction
from apps.telephony.services.ingress.events import get_or_create_interaction
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.initialisation import initialize_voice_session


async def initialize_outbound_session(
    *,
    attempt_id: UUID,
    channel_connection_id: UUID,
    to_number: str,
    provider_call_id: str,
    room_name: str,
    voice_agent_version_id: str | None = None,
) -> VoiceSession:
    """The dialler may not have recorded the attempt yet, so both sides create
    the same outbound interaction idempotently."""

    attempt = await DialAttempt.objects.filter(pk=attempt_id).afirst()
    connection = None

    if attempt is not None:
        connection = await (
            ChannelConnection.objects.select_related("organisation", "contact_centre")
            .filter(
                pk=channel_connection_id,
                organisation_id=attempt.organisation_id,
                status=ChannelConnection.Status.ACTIVE,
            )
            .afirst()
        )

    if connection is None or provider_call_id != f"out-{attempt_id}":
        raise NotFoundError("No dial attempt matches this outbound call.")

    await _outbound_interaction(
        connection=connection, provider_call_id=provider_call_id, to_number=to_number
    )

    return await initialize_voice_session(
        connection_id=connection.id,
        provider_connection_id=connection.provider_account_id,
        provider_call_id=provider_call_id,
        room_name=room_name,
        voice_agent_version_id=voice_agent_version_id,
    )


async def _outbound_interaction(*, connection, provider_call_id, to_number):
    from asgiref.sync import sync_to_async

    return await sync_to_async(get_or_create_interaction)(
        connection=connection,
        provider_call_id=provider_call_id,
        from_number=connection.inbound_number,
        to_number=to_number,
        direction=Interaction.Direction.OUTBOUND,
    )
