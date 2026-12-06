"""LLM pipeline builder — plugins or LiveKit Inference via provider factory."""

from livekit.agents import llm

from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.pipeline.providers import build_llm
from voice_worker.builders.pipeline.resolve import resolve_llm


class LLMBuilder:
    def __init__(self, ctx: VoiceAgentContext) -> None:
        self._ctx = ctx
        self._config = ctx.config

    def build(self) -> llm.LLM:
        resolved = resolve_llm(self._config)
        return build_llm(resolved)
