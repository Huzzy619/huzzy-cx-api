"""Turn detection and interruption tuning builder."""

import logging

from livekit.agents import TurnHandlingOptions

from voice_worker.builders.utils import scale_to_range
from voice_worker.schemas import AgentConfig

logger = logging.getLogger(__name__)


class TurnHandlingBuilder:
    def __init__(self, config: AgentConfig) -> None:
        self._config = config

    def build(self) -> TurnHandlingOptions:
        speech = self._config.speech_config
        turn_detection = self._turn_detection()
        if not speech:
            return TurnHandlingOptions(turn_detection=turn_detection)

        min_delay = scale_to_range(speech.responsiveness, high=1.0, low=0.2)
        max_delay = max(min_delay + 0.5, 3.0)
        min_duration = scale_to_range(
            speech.interruption_sensitivity, high=0.8, low=0.2
        )
        return TurnHandlingOptions(
            turn_detection=turn_detection,
            endpointing={
                "mode": "fixed",
                "min_delay": min_delay,
                "max_delay": max_delay,
            },
            interruption={
                "mode": "adaptive",
                "min_duration": min_duration,
                "min_words": 0,
            },
        )

    @staticmethod
    def _turn_detection():
        """Prefer MultilingualModel, else VAD when weights are unavailable."""

        try:
            from livekit.plugins.turn_detector.multilingual import MultilingualModel

            return MultilingualModel()
        except Exception as exc:  # noqa: BLE001 — local/offline without HF cache
            logger.warning(
                "Multilingual turn detector unavailable (%s); using VAD turn detection",
                exc,
            )
            return "vad"
