"""LLM pipeline builder.

Every spoken turn uses LiveKit Inference, or one approved OpenAI-compatible
endpoint from the published version.
"""

from livekit.agents import inference, llm

from voice_worker.builders.context import VoiceAgentContext
from voice_worker.constants import DEFAULT_LLM, DEFAULT_LLM_FALLBACK


class LLMBuilder:
    def __init__(self, ctx: VoiceAgentContext) -> None:
        self._ctx = ctx
        self._config = ctx.config

    def build(self) -> llm.LLM:
        from voice_worker.config import get_settings

        settings = get_settings()
        primary_model = self._config.model or DEFAULT_LLM
        if settings.custom_llm_model and primary_model == settings.custom_llm_model:
            from livekit.plugins import openai as openai_plugin

            llm_kwargs: dict = {
                "model": primary_model,
                "temperature": self._config.temperature,
            }
            if settings.custom_llm_base_url:
                llm_kwargs["base_url"] = settings.custom_llm_base_url
            if settings.custom_llm_api_key:
                llm_kwargs["api_key"] = settings.custom_llm_api_key
            primary: llm.LLM = openai_plugin.LLM(**llm_kwargs)
        else:
            primary = inference.LLM(model=primary_model)

        return llm.FallbackAdapter([primary, inference.LLM(model=DEFAULT_LLM_FALLBACK)])
