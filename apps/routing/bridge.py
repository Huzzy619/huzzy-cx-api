"""LiveKit grants and room administration for a call already in progress."""

import logging
from datetime import timedelta

from django.conf import settings
from livekit.api import AccessToken, VideoGrants
from livekit.protocol.models import ParticipantInfo

from apps.telephony.services.livekit.media_plane import MediaPlane

logger = logging.getLogger(__name__)

# The voice worker when it only listens and writes down what people say.
SCRIBE_PREFIX = "scribe-"


def mint_room_token(
    *, plane: MediaPlane, room_name: str, identity: str, publish: bool
) -> str:
    plane.require_token_credentials()

    grants = VideoGrants(
        room_join=True,
        room=room_name,
        can_publish=publish,
        can_subscribe=True,
        can_publish_data=publish,
        hidden=not publish,
    )
    return (
        AccessToken(plane.api_key, plane.api_secret)
        .with_identity(identity)
        .with_grants(grants)
        # Only joining needs it; LiveKit refreshes tokens for connected clients.
        .with_ttl(timedelta(seconds=settings.LIVEKIT_ROOM_TOKEN_TTL_SECONDS))
        .to_jwt()
    )


def ai_participant_identities(participants: list[dict]) -> list[str]:
    """The assistant is whoever LiveKit says joined as an agent.

    Callers are SIP, connector or standard participants, and supervisors and
    recorders must stay too. The scribe joins as an agent as well, but it belongs
    to the people on the call, so it stays when the assistant goes.
    """

    return [
        str(row.get("identity", ""))
        for row in participants
        if row.get("kind") == ParticipantInfo.Kind.AGENT
        and not str(row.get("identity", "")).startswith(SCRIBE_PREFIX)
    ]


async def drop_ai_from_live_room(plane: MediaPlane, room_name: str) -> list[str]:
    """Remove the assistant once a human has accepted. Raises if it cannot."""

    control = plane.control()
    if control is None:
        raise ConnectionError(f"LiveKit ({plane.name}) is not configured")

    identities = ai_participant_identities(await control.list_participants(room_name))
    for identity in identities:
        await control.remove_participant(room_name, identity)

    return identities
