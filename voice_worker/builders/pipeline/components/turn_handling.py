"""Turn detection and interruption tuning builder."""

from livekit.agents import TurnHandlingOptions, inference
from livekit.agents.voice.turn import InterruptionOptions

from voice_worker.builders.utils import scale_to_range
from voice_worker.config.capabilities import Capabilities
from voice_worker.config.schemas import AgentConfig


class TurnHandlingBuilder:
    def __init__(self, config: AgentConfig, capabilities: Capabilities) -> None:
        self._config = config
        self._capabilities = capabilities

    def build(self) -> TurnHandlingOptions:
        # Both choices are explicit: left to itself the SDK picks by whether it
        # is in dev mode, which is not what decides what we may call.
        turn_detection = inference.TurnDetector(
            version=self._capabilities.turn_detector_version
        )
        interruption: InterruptionOptions = {
            "mode": self._capabilities.interruption_mode
        }
        speech = self._config.speech_config
        if not speech:
            return TurnHandlingOptions(
                turn_detection=turn_detection, interruption=interruption
            )

        min_delay = scale_to_range(speech.responsiveness, high=1.0, low=0.2)
        max_delay = max(min_delay + 0.5, 3.0)
        interruption["min_duration"] = scale_to_range(
            speech.interruption_sensitivity, high=0.8, low=0.2
        )
        interruption["min_words"] = 0

        return TurnHandlingOptions(
            turn_detection=turn_detection,
            endpointing={
                "mode": "fixed",
                "min_delay": min_delay,
                "max_delay": max_delay,
            },
            interruption=interruption,
        )
