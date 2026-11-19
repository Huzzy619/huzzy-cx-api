"""LiveKit grants for the same room the caller is already in."""

import logging

from django.conf import settings
from livekit.api import AccessToken, VideoGrants

logger = logging.getLogger(__name__)


def mint_room_token(*, room_name: str, identity: str, publish: bool) -> str:
    api_key = settings.LIVEKIT_API_KEY or "devkey"
    api_secret = settings.LIVEKIT_API_SECRET or "secret_dev_key_koracx_32chars_min"
    grants = VideoGrants(
        room_join=True,
        room=room_name,
        can_publish=publish,
        can_subscribe=True,
        can_publish_data=publish,
        hidden=not publish,
    )
    return (
        AccessToken(api_key, api_secret)
        .with_identity(identity)
        .with_grants(grants)
        .to_jwt()
    )


def remove_ai_participants(room_name, participants, remover) -> list[str]:
    """Remove every non-SIP participant. The customer leg stays."""

    removed: list[str] = []
    for participant in participants:
        kind = str(participant.get("kind", "")).lower()
        identity = str(participant.get("identity", ""))
        if kind in {"sip", "3", "participant_kind_sip"} or identity.lower().startswith(
            "sip"
        ):
            continue
        remover(room_name, identity)
        removed.append(identity)
    return removed


async def drop_ai_from_live_room(room_name: str) -> list[str]:
    """Ask LiveKit to remove the assistant once a human has accepted.

    Tests inject their own participant list. This path runs only when the
    server URL and API credentials are set.
    """

    if not room_name:
        return []
    url = settings.LIVEKIT_URL
    api_key = settings.LIVEKIT_API_KEY
    api_secret = settings.LIVEKIT_API_SECRET
    if not (url and api_key and api_secret):
        return []

    from livekit.api import LiveKitAPI
    from livekit.protocol.room import ListParticipantsRequest, RoomParticipantIdentity

    async def _drop() -> list[str]:
        client = LiveKitAPI(url, api_key, api_secret)
        try:
            listed = await client.room.list_participants(
                ListParticipantsRequest(room=room_name)
            )
            participants = [
                {"identity": row.identity, "kind": row.kind}
                for row in listed.participants
            ]
            pending: list[str] = []
            removed = remove_ai_participants(
                room_name,
                participants,
                lambda _room, identity: pending.append(identity),
            )
            for identity in pending:
                await client.room.remove_participant(
                    RoomParticipantIdentity(room=room_name, identity=identity)
                )
            return removed
        finally:
            await client.aclose()

    try:
        return await _drop()
    except Exception:
        logger.exception("Failed to remove the assistant from %s", room_name)
        return []
        return []
        return []
