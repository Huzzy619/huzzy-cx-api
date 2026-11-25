"""Text-to-speech pipeline builder — plugins or LiveKit Inference."""

from livekit.agents import tts

from voice_worker.builders.pipeline.providers import build_tts
from voice_worker.builders.pipeline.resolve import resolve_pipeline
from voice_worker.schemas import AgentConfig


class TTSBuilder:
    def __init__(self, config: AgentConfig) -> None:
        self._config = config

    def build(self) -> tts.TTS | tts.FallbackAdapter:
        resolved = resolve_pipeline(self._config).tts
        return build_tts(resolved)
