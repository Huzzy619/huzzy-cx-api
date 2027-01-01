"""Start a recording on the server that holds the room."""

from apps.interactions.origin import is_direct_call
from apps.telephony.services.livekit.media_plane import media_plane
from apps.voice_agents.models import VoiceSession


def recording_enabled(config: dict, *, is_simulation: bool) -> bool:
    """An AI agent's calls are not recorded unless the agent says so.

    ``recording_required`` records from the start of the call. A disclosure
    that is read to the caller also turns recording on. ``simulation_recording``
    applies to test calls only.
    """

    if config.get("recording_required"):
        return True

    disclosure = str(config.get("recording_disclosure") or "").strip()
    if disclosure and config.get("read_recording_disclosure"):
        return True

    return is_simulation and bool(config.get("simulation_recording"))


async def start_session_recording(session: VoiceSession) -> dict:
    """Idempotent. Direct calls are always recorded.

    Errors from LiveKit itself are raised to the caller.
    """

    if session.egress_id:
        return {"egress_id": session.egress_id, "started": False}

    from apps.interactions.models import Interaction
    from apps.voice_agents.models import VoiceAgentVersion

    interaction = await Interaction.objects.select_related("organisation").aget(
        pk=session.interaction_id
    )
    version = await VoiceAgentVersion.objects.filter(
        pk=session.voice_agent_version_id
    ).afirst()
    config = (version.config if version else None) or {}
    if not is_direct_call(interaction) and not recording_enabled(
        config, is_simulation=interaction.is_simulation
    ):
        return _unavailable("recording_not_enabled")

    plane = media_plane(session.media_plane)
    control = plane.control()
    if control is None:
        return _unavailable("livekit_unconfigured")
    if not plane.recording_endpoint:
        return _unavailable(f"recording_unavailable: {plane.recording_setup_hint}")

    from apps.interactions.services.transcripts.artifacts import (
        ensure_pending_recording,
    )

    await ensure_pending_recording(interaction=interaction)

    session.egress_id = await control.start_audio_egress(
        room_name=session.room_name,
        interaction_id=str(session.interaction_id),
        s3_endpoint=plane.recording_endpoint,
    )

    await session.asave(update_fields=["egress_id", "updated_at"])

    return {"egress_id": session.egress_id, "started": True}


def _unavailable(reason: str) -> dict:
    return {"egress_id": "", "started": False, "error": reason}
