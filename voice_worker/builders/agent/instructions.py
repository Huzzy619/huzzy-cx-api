"""System prompt and instruction augmentation from voice-agent config."""

from typing import Any

from voice_worker.builders.agent.prompting import compose_prompt_from_config
from voice_worker.config.schemas import AgentConfig

try:
    from livekit.agents.beta import Instructions
except ImportError:  # pragma: no cover - older SDK fallback
    Instructions = None  # type: ignore[misc, assignment]


class InstructionsBuilder:
    def __init__(self, config: AgentConfig) -> None:
        self._config = config

    def build(self) -> str | Any:
        composed = compose_prompt_from_config(self._config)
        mode = (self._config.mode or "voice").lower()
        if mode == "both" and Instructions is not None:
            return Instructions(audio=composed.audio, text=composed.text)

        return composed.for_mode(mode)
