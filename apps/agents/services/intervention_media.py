"""Who hears the supervisor, enforced by the LiveKit server (S26 · INT-80).

The browser never decides the audience. The API grants or revokes the
supervisor's publish permission and sets every other participant's
subscription to the supervisor's audio, so a modified client cannot whisper to
the caller or keep talking after it was moved back to Monitor.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from livekit.api import AccessToken, LiveKitAPI, TwirpError, VideoGrants
from livekit.protocol.models import (
    ParticipantInfo,
    ParticipantPermission,
    TrackSource,
    TrackType,
)
from livekit.protocol.room import (
    ListParticipantsRequest,
    RoomParticipantIdentity,
    UpdateParticipantRequest,
    UpdateSubscriptionsRequest,
)

from apps.common.db import release_db_connection
from apps.routing.bridge import SCRIBE_PREFIX
from apps.telephony.services.livekit.media_plane import MediaPlane

logger = logging.getLogger(__name__)

DESK_AGENT_PREFIX = "softphone-"
SUPERVISOR_PREFIX = "supervisor-"
# Read by the voice worker: a supervisor who owns the call means the AI leaves.
INTERVENTION_ATTRIBUTE = "kora.intervention"

SPEAKING_MODES = frozenset({"whisper", "barge", "takeover"})


@dataclass
class Participant:
    identity: str
    kind: int = 0
    audio_track_sids: list[str] = field(default_factory=list)

    @property
    def is_desk_agent(self) -> bool:
        return self.identity.startswith(DESK_AGENT_PREFIX)

    @property
    def is_ai(self) -> bool:
        return self.kind == ParticipantInfo.Kind.AGENT and not self.is_scribe

    @property
    def is_scribe(self) -> bool:
        return self.identity.startswith(SCRIBE_PREFIX)


def supervisor_identity(user_id) -> str:
    return f"{SUPERVISOR_PREFIX}{user_id}"


def mint_intervention_token(
    *, plane: MediaPlane, room_name: str, identity: str, mode: str
) -> str:
    """Monitor joins hidden, without publish. Speaking modes may publish a mic only."""

    plane.require_token_credentials()
    speaking = mode in SPEAKING_MODES
    grants = VideoGrants(
        room_join=True,
        room=room_name,
        can_publish=speaking,
        can_publish_sources=["microphone"] if speaking else None,
        can_subscribe=True,
        can_publish_data=False,
        hidden=not speaking,
    )

    return (
        AccessToken(plane.api_key, plane.api_secret)
        .with_identity(identity)
        .with_grants(grants)
        .with_ttl(timedelta(seconds=settings.LIVEKIT_ROOM_TOKEN_TTL_SECONDS))
        .to_jwt()
    )


class InterventionMedia:
    """Thin LiveKit server API wrapper. Tests replace it with a fake."""

    def __init__(self, plane: MediaPlane) -> None:
        self.plane = plane

    async def _client(self) -> LiveKitAPI:
        await release_db_connection()

        if not (self.plane.url and self.plane.api_key and self.plane.api_secret):
            raise ConnectionError(f"LiveKit ({self.plane.name}) is not configured")

        return LiveKitAPI(self.plane.url, self.plane.api_key, self.plane.api_secret)

    async def participants(self, room: str) -> list[Participant]:
        lk = await self._client()

        try:
            listed = await lk.room.list_participants(ListParticipantsRequest(room=room))
        finally:
            await lk.aclose()

        rows = []
        for info in listed.participants:
            audio = [
                track.sid
                for track in info.tracks
                if track.type == TrackType.AUDIO
                and track.source in (TrackSource.MICROPHONE, TrackSource.UNKNOWN)
            ]
            rows.append(
                Participant(
                    identity=info.identity, kind=info.kind, audio_track_sids=audio
                )
            )

        return rows

    async def set_speaking(self, room: str, identity: str, *, mode: str) -> None:
        speaking = mode in SPEAKING_MODES
        permission = ParticipantPermission(
            can_subscribe=True,
            can_publish=speaking,
            can_publish_data=False,
            can_publish_sources=[TrackSource.MICROPHONE] if speaking else [],
            hidden=not speaking,
        )

        lk = await self._client()

        try:
            await lk.room.update_participant(
                UpdateParticipantRequest(
                    room=room,
                    identity=identity,
                    permission=permission,
                    attributes={INTERVENTION_ATTRIBUTE: mode},
                )
            )
        finally:
            await lk.aclose()

    async def set_subscribed(
        self, room: str, identity: str, track_sids: list[str], subscribe: bool
    ) -> None:
        lk = await self._client()
        try:
            await lk.room.update_subscriptions(
                UpdateSubscriptionsRequest(
                    room=room,
                    identity=identity,
                    track_sids=track_sids,
                    subscribe=subscribe,
                )
            )
        finally:
            await lk.aclose()

    async def remove(self, room: str, identity: str) -> None:
        lk = await self._client()
        try:
            await lk.room.remove_participant(
                RoomParticipantIdentity(room=room, identity=identity)
            )
        finally:
            await lk.aclose()


def hears_supervisor(participant: Participant, mode: str) -> bool:
    if mode in {"barge", "takeover"}:
        return True
    if mode == "whisper":
        return participant.is_desk_agent

    return False


async def apply_mode(
    media: InterventionMedia, *, room: str, identity: str, mode: str
) -> dict:
    """Make the room match ``mode``. Safe to call repeatedly.

    Returns what was enforced so the caller can audit it. If the supervisor has
    not joined yet, the join token's grants apply and this runs again on sync.
    """

    try:
        participants = await media.participants(room)
    except TwirpError as exc:
        # The room is created when the first person joins; until then only grants apply.
        if exc.code != "not_found":
            raise
        participants = []

    supervisor = next((p for p in participants if p.identity == identity), None)
    others = [p for p in participants if p.identity != identity]
    removed: list[str] = []

    if mode == "takeover":
        for participant in others:
            if participant.is_desk_agent or participant.is_ai:
                await media.remove(room, participant.identity)
                removed.append(participant.identity)
        others = [p for p in others if p.identity not in removed]

    if supervisor is None:
        return {"joined": False, "audience": [], "removed": removed}

    await media.set_speaking(room, identity, mode=mode)
    audience: list[str] = []
    tracks = supervisor.audio_track_sids
    for participant in others:
        hears = hears_supervisor(participant, mode)
        if hears:
            audience.append(participant.identity)
        if tracks:
            await media.set_subscribed(room, participant.identity, tracks, hears)

    return {
        "joined": True,
        "audience": audience,
        "removed": removed,
        "tracks": len(tracks),
    }
