"""LLM pipeline builder: LangGraph supervisor, or LiveKit Inference.

The LangGraph supervisor is the live LLM for every voice turn: it classifies
intent, delegates knowledge questions to RAG (retrieval goes through the
platform knowledge API), may surface LiveKit tool calls, and produces the
spoken answer. ``USE_LANGGRAPH_LLM=False`` restores the previous LiveKit
Inference path for debugging.
"""

from __future__ import annotations

from livekit.agents import inference, llm

from voice_worker.builders.context import VoiceAgentContext
from voice_worker.config import get_settings
from voice_worker.constants import DEFAULT_LLM, DEFAULT_LLM_FALLBACK
from voice_worker.graph.llm_adapter import LangGraphLLMAdapter


class LLMBuilder:
    def __init__(self, ctx: VoiceAgentContext) -> None:
        self._ctx = ctx
        self._config = ctx.config

    def build(self) -> llm.LLM:
        settings = get_settings()
        if settings.use_langgraph_llm:
            return LangGraphLLMAdapter(self._ctx)

        primary_model = self._config.model or DEFAULT_LLM
        if settings.custom_llm_model and primary_model == settings.custom_llm_model:
            from livekit.plugins import openai as openai_plugin

            primary: llm.LLM = openai_plugin.LLM(
                model=primary_model,
                base_url=settings.custom_llm_base_url or None,
                api_key=settings.custom_llm_api_key or None,
                temperature=self._config.temperature,
            )
        else:
            primary = inference.LLM(model=primary_model)

        return llm.FallbackAdapter([primary, inference.LLM(model=DEFAULT_LLM_FALLBACK)])