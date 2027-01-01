"""Ask the voice worker to join a call that people are having.

It never speaks. It dials when asked to, transcribes both sides, and sends what
was said once the call is over.
"""

import logging
from typing import Any

from django.conf import settings

from apps.interactions.models import Interaction
from apps.interactions.services.transcripts.human_transcript import note_requested
from apps.telephony.services.livekit.media_plane import media_plane
from apps.voice_agents.models import VoiceSession

logger = logging.getLogger(__name__)

PERSON_CALL_MODE = "person_call"


async def send_scribe(
    *, session: VoiceSession, interaction: Interaction, dial: dict | None = None
) -> bool:
    """False when the worker could not be asked. The call itself is unaffected."""

    control = media_plane(session.media_plane).control()
    if control is None or not session.room_name:
        return False

    metadata: dict[str, Any] = {
        "mode": PERSON_CALL_MODE,
        "organisation_id": str(session.organisation_id),
        "interaction_id": str(interaction.id),
        "voice_session_id": str(session.id),
        "room_name": session.room_name,
    }

    if dial:
        metadata["dial"] = dial

    try:
        await control.create_agent_dispatch(
            room_name=session.room_name,
            agent_name=settings.VOICE_AGENT_NAME,
            metadata=metadata,
        )
    except Exception:  # noqa: BLE001 - the caller decides what a failure means
        logger.exception("Could not send the scribe to %s", session.room_name)
        return False

    await note_requested(interaction=interaction, request_id=str(session.id))
    return True
