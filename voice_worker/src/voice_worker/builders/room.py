"""Room I/O options builder (noise cancellation)."""

from __future__ import annotations

from livekit.agents import room_io
from livekit.plugins import noise_cancellation

from voice_worker.schemas import AgentConfig


class RoomOptionsBuilder:
    def __init__(
        self,
        config: AgentConfig,
        *,
        noise_cancellation_mode: str = "BVCTelephony",
    ) -> None:
        self._config = config
        self._noise_cancellation_mode = noise_cancellation_mode

    def build(self) -> room_io.RoomOptions:
        use_noise_cancellation = True
        transcription = self._config.transcription_config
        if transcription:
            use_noise_cancellation = transcription.background_noise_denoising

        if not use_noise_cancellation:
            return room_io.RoomOptions()
        model = (
            noise_cancellation.BVCTelephony()
            if self._noise_cancellation_mode == "BVCTelephony"
            else noise_cancellation.BVC()
        )
        return room_io.RoomOptions(
            audio_input=room_io.AudioInputOptions(noise_cancellation=model)
        )
