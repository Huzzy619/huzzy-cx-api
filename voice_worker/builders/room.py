"""Room I/O options builder (noise cancellation).

LiveKit Cloud transport: Krisp voice isolation (the telephony model for SIP
callers), metered by LiveKit. Self-hosted transport cannot use those models;
with an ``AI_COUSTICS_API_KEY`` the worker uses ai-coustics Voice Focus
instead, authenticated against ai-coustics directly (LiveKit docs: Noise &
echo cancellation, "Self-hosted authentication"). Without either, denoising
is off and each call that asked for it says so in the log.
"""

import logging
from typing import Any

from livekit import rtc
from livekit.agents import room_io

from voice_worker.config.capabilities import Capabilities
from voice_worker.config.schemas import AgentConfig

logger = logging.getLogger(__name__)


def noise_selector(params: Any) -> Any:
    """LiveKit's telephony model is for phone audio only."""

    from livekit.plugins import krisp

    if params.participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP:
        return krisp.voice_isolation_telephony()

    return krisp.voice_isolation()


def ai_coustics_selector(license_key: str) -> Any:
    """Voice Focus for people; other agents in the room are left untouched."""

    from livekit.plugins import ai_coustics

    def select(params: Any) -> Any:
        if params.participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
            return None
        return ai_coustics.audio_enhancement(
            model=ai_coustics.EnhancerModel.QUAIL_VF_S,
            auth=ai_coustics.Auth.ai_coustics_api(license_key=license_key),
        )

    return select


class RoomOptionsBuilder:
    def __init__(
        self,
        config: AgentConfig,
        capabilities: Capabilities,
        *,
        ai_coustics_key: str = "",
    ) -> None:
        self._config = config
        self._capabilities = capabilities
        self._ai_coustics_key = ai_coustics_key

    def build(self) -> room_io.RoomOptions:
        transcription = self._config.transcription_config
        wanted = bool(transcription and transcription.background_noise_denoising)
        if not wanted:
            return room_io.RoomOptions()

        # Plugins register themselves on import and must be imported on the
        # job's main thread, before the selector runs.
        if self._capabilities.cloud_transport:
            from livekit.plugins import krisp  # noqa: F401

            selector = noise_selector
        elif self._ai_coustics_key:
            from livekit.plugins import ai_coustics  # noqa: F401

            selector = ai_coustics_selector(self._ai_coustics_key)
        else:
            logger.warning(
                "Background denoising was requested but is off: self-hosted "
                "transport needs AI_COUSTICS_API_KEY (or LiveKit Cloud)."
            )
            return room_io.RoomOptions()

        return room_io.RoomOptions(
            audio_input=room_io.AudioInputOptions(noise_cancellation=selector)
        )
