"""Open a SIP call from what the worker sees on the caller's participant.

The dispatch rule puts the agent in the room, so the worker can arrive before
the ``participant_joined`` webhook, or without it. Both run the same
idempotent open-call path.
"""

from apps.common.exceptions import NotFoundError
from apps.telephony.models import InboundDid, SipTrunk
from apps.telephony.ports import CanonicalVoiceEvent
from apps.telephony.services.ingress.livekit import open_sip_call
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.initialisation import initialize_voice_session


async def initialize_sip_session(
    *,
    room_name: str,
    call_id: str,
    trunk_id: str,
    trunk_phone_number: str,
    from_number: str = "",
) -> VoiceSession:
    # The dialled number picks the tenant, and the trunk must be the one that
    # number is provisioned on.
    did = await (
        InboundDid.objects.select_related("channel_connection")
        .filter(
            e164=trunk_phone_number,
            status=InboundDid.Status.ACTIVE,
            trunk__status=SipTrunk.Status.ACTIVE,
            trunk__livekit_trunk_id=trunk_id,
        )
        .afirst()
    )
    if did is None or not trunk_id or not call_id:
        raise NotFoundError("No active number matches this SIP call.")

    outcome = await open_sip_call(
        CanonicalVoiceEvent(
            provider_connection_id=trunk_id,
            provider_call_id=call_id,
            provider_event_id=f"sip-worker-{call_id}",
            event_type="call.initiated",
            from_number=from_number,
            to_number=trunk_phone_number,
            room_name=room_name,
        )
    )

    return await initialize_voice_session(
        # Numbers on one trunk share a provider id, so name the connection.
        connection_id=outcome.interaction.channel_connection_id,
        provider_connection_id=did.channel_connection.provider_account_id,
        provider_call_id=call_id,
        room_name=room_name,
        voice_agent_version_id=(
            str(did.voice_agent_version_id) if did.voice_agent_version_id else None
        ),
    )
