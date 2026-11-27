"""Speech-to-text pipeline builder — plugins or LiveKit Inference."""

from livekit.agents import stt, vad

from voice_worker.builders.pipeline.providers import build_stt
from voice_worker.builders.pipeline.resolve import resolve_pipeline
from voice_worker.schemas import AgentConfig


class STTBuilder:
    def __init__(self, config: AgentConfig, *, vad_instance: vad.VAD | None = None):
        self._config = config
        self._vad = vad_instance

    def build(self) -> stt.STT:
        resolved = resolve_pipeline(self._config).stt
        return build_stt(resolved, vad_instance=self._vad)
