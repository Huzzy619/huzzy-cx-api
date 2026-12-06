"""Room I/O options builder (noise cancellation)."""

from typing import Any

from livekit import rtc
from livekit.agents import room_io

from voice_worker.config.capabilities import Capabilities
from voice_worker.config.schemas import AgentConfig


def noise_selector(params: Any) -> Any:
    """LiveKit's telephony model is for phone audio only."""
    from livekit.plugins import krisp

    if params.participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP:
        return krisp.voice_isolation_telephony()
    return krisp.voice_isolation()


class RoomOptionsBuilder:
    def __init__(self, config: AgentConfig, capabilities: Capabilities) -> None:
        self._config = config
        self._capabilities = capabilities

    def build(self) -> room_io.RoomOptions:
        transcription = self._config.transcription_config
        wanted = bool(transcription and transcription.background_noise_denoising)
        if not (wanted and self._capabilities.cloud_transport):
            return room_io.RoomOptions()
        # Plugins register themselves on import and must be imported on the
        # job's main thread, before the selector runs.
        from livekit.plugins import krisp  # noqa: F401

        return room_io.RoomOptions(
            audio_input=room_io.AudioInputOptions(noise_cancellation=noise_selector)
        )
