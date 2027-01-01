"""Voice mode and dictation sessions (AK14–AK16; ASK-VOICE-20 to 23, 80 to 82).

Each session is one LiveKit room, ``assistant-<uuid>``, with one person in it
and the assistant worker dispatched to it. The worker only hears and speaks:
it holds no token, runs no model and reads no tenant data (ASK-VOICE-01, 02).
Its dispatch metadata carries only the mode, the voice and the language.

The server times every session, so the app cannot under-report. Ending one
charges credits for the time against the daily cap that Ask Kora's answers
also use; over the cap, a new voice session is refused (dictation still works).
"""

import logging
import uuid
from datetime import timedelta
from typing import Any
from uuid import UUID

from django.conf import settings
from django.utils import timezone
from livekit.api import AccessToken, VideoGrants

from apps.assistant.models import AssistantVoiceSession
from apps.assistant.repositories.assistant import assistant_voice_session_repository
from apps.assistant.services.changes import writes
from apps.assistant.services.runs import metering
from apps.common.base_service import BaseService
from apps.common.exceptions import (
    NotFoundError,
    RateLimitedError,
    ServiceUnavailableError,
)
from apps.common.security import SecurityContext
from apps.telephony.services.livekit.media_plane import SELF_HOSTED, media_plane

logger = logging.getLogger(__name__)

ROOM_PREFIX = "assistant-"
IDENTITY_PREFIX = "kora-user-"


def room_name() -> str:
    return f"{ROOM_PREFIX}{uuid.uuid4()}"


def participant_identity(user_id: str) -> str:
    # Never the desk prefix: the telephony webhooks act on those (ASK-VOICE-22).
    return f"{IDENTITY_PREFIX}{user_id}"


def dispatch_metadata(
    mode: str, language: str | None, voice: str | None = None
) -> dict[str, Any]:
    metadata: dict[str, Any] = {"mode": mode}

    if language:
        metadata["language"] = language

    if mode == "assistant":
        # The person's own choice, else the deployment's default.
        chosen = voice or settings.ASSISTANT_VOICE_TTS_VOICE
        if chosen:
            metadata["voice"] = chosen

    return metadata


def join_token(*, plane, room: str, identity: str) -> tuple[str, Any]:
    """A token for one room, for a microphone and data, nothing else."""

    plane.require_token_credentials()
    ttl = timedelta(seconds=settings.ASSISTANT_VOICE_TOKEN_JOIN_SECONDS)

    grants = VideoGrants(
        room_join=True,
        room=room,
        can_publish=True,
        can_publish_sources=["microphone"],
        can_subscribe=True,
        can_publish_data=True,
    )

    token = (
        AccessToken(plane.api_key, plane.api_secret)
        .with_identity(identity)
        .with_grants(grants)
        .with_ttl(ttl)
        .to_jwt()
    )

    return token, timezone.now() + ttl


async def finish_session(
    session: AssistantVoiceSession, control
) -> AssistantVoiceSession:
    """Charge a session for the time it ran and close its room. Idempotent."""

    if session.ended_at is not None:
        return session

    now = timezone.now()
    seconds = min(
        max(int((now - session.created_at).total_seconds()), 0),
        settings.ASSISTANT_VOICE_MAX_SECONDS,
    )
    session = await assistant_voice_session_repository.aupdate(
        session,
        {
            "ended_at": now,
            "seconds": seconds,
            "credits": metering.voice_credits_for(
                seconds, dictation=session.mode == AssistantVoiceSession.Mode.DICTATION
            ),
        },
    )

    await metering.record_voice_usage(session)

    if control is not None:
        try:
            await control.delete_room(session.room)
        except Exception:  # noqa: BLE001 - the room may be gone already
            logger.info("Could not close the voice room", exc_info=True)

    return session


class StartVoiceSessionService(BaseService):
    def __init__(
        self,
        *,
        principal: SecurityContext,
        mode: str,
        thread_id: UUID | None = None,
        language: str | None = None,
    ) -> None:
        self.principal = principal
        self.mode = mode
        self.thread_id = thread_id
        self.language = language

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        await self._require_allowed()
        plane = media_plane(SELF_HOSTED)
        control = plane.control()
        if control is None:
            raise ServiceUnavailableError("Voice isn't available right now.")

        await self._end_previous(control)
        room = room_name()
        token, expires_at = join_token(
            plane=plane,
            room=room,
            identity=participant_identity(str(self.principal.user_id)),
        )

        await assistant_voice_session_repository.acreate(
            organisation_id=self.principal.organisation_id,
            user_id=self.principal.user_id,
            room=room,
            mode=self.mode,
        )

        await control.create_agent_dispatch(
            room_name=room,
            agent_name=settings.ASSISTANT_VOICE_AGENT_NAME,
            metadata=dispatch_metadata(self.mode, self.language, await self._voice()),
        )

        return {
            "url": plane.public_url,
            "token": token,
            "room": room,
            "expires_at": expires_at,
        }

    async def _voice(self) -> str | None:
        """The provider id of this person's chosen voice, never one the app sent."""

        if self.mode != "assistant":
            return None

        from apps.assistant.services.voice.preferences import user_settings_for
        from apps.assistant.voices.catalogue import voice_for

        saved = await user_settings_for(self.principal)

        return voice_for(saved["voice_id"]).provider_id

    async def _require_allowed(self) -> None:
        if not settings.ASSISTANT_VOICE_ENABLED:
            raise NotFoundError("Voice isn't turned on.")

        current = await writes.settings_for(self.principal.organisation_id)
        if not current["voice_enabled"]:
            raise NotFoundError("Voice isn't turned on for this organisation.")

        # Over the daily budget, talking to Kora ends; dictation costs little
        # and only types, so it stays (ASK-VOICE-82).
        if self.mode == "assistant" and await metering.over_daily_cap(
            self.principal.organisation_id
        ):
            raise RateLimitedError(
                "Your organisation has used today's Ask Kora budget. "
                "Typing and dictation still work.",
                retry_after=3600,
            )

    async def _end_previous(self, control) -> None:
        """One voice session per person: a new one ends the old (ASK-VOICE-21)."""

        for old in await assistant_voice_session_repository.open_for_user(
            organisation_id=self.principal.organisation_id,
            user_id=self.principal.user_id,
        ):
            await finish_session(old, control)


class EndVoiceSessionService(BaseService):
    """The app says a session is over; the server charges for its own timing."""

    def __init__(self, *, principal: SecurityContext, room: str) -> None:
        self.principal = principal
        self.room = room

    async def process(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        session = await assistant_voice_session_repository.afilter_first(
            organisation_id=self.principal.organisation_id,
            user_id=self.principal.user_id,
            room=self.room,
        )
        if session is None:
            raise NotFoundError("That voice session doesn't exist.")

        session = await finish_session(session, media_plane(SELF_HOSTED).control())
        return {"seconds": session.seconds, "credits": session.credits}
