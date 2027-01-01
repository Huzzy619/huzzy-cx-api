"""OpenAI LLM, STT and TTS through ``livekit.plugins.openai``.

STT takes an ISO 639-1 ``language``; TTS takes ``voice`` and no language.
"""

from __future__ import annotations

from typing import Any

from livekit.agents import llm, stt, tts

from voice_worker.builders.pipeline.resolve import (
    ResolvedLlm,
    ResolvedStt,
    ResolvedTts,
    has_feature,
)
from voice_worker.builders.pipeline.specs.base import ProviderSpec
from voice_worker.config.settings import WorkerSettings

DEFAULT_VOICE = "alloy"
REASONING_EFFORT = "low"


class OpenAILLM(ProviderSpec[ResolvedLlm, llm.LLM]):
    """``openai.responses.LLM``: the Responses API LiveKit recommends for
    OpenAI, and the only one that runs tools on GPT-6.1 and GPT-6.2.

    Reasoning models take a reasoning effort instead of a temperature. Low
    effort keeps a voice turn fast, as LiveKit Inference does by default.
    """

    layer = "llm"
    provider = "openai"
    api_key_field = "openai_api_key"

    def plugin_kwargs(
        self, resolved: ResolvedLlm, settings: WorkerSettings
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"model": resolved.model}

        if has_feature(self.layer, self.provider, resolved.model, "reasoning"):
            kwargs["reasoning_effort"] = REASONING_EFFORT
        else:
            kwargs["temperature"] = resolved.temperature

        return kwargs | self.api_key(settings)

    def create(self, **kwargs: Any) -> llm.LLM:
        from livekit.plugins import openai
        from openai.types import Reasoning

        effort = kwargs.pop("reasoning_effort", None)
        if effort:
            kwargs["reasoning"] = Reasoning(effort=effort)

        return openai.responses.LLM(**kwargs)


class OpenAISTT(ProviderSpec[ResolvedStt, stt.STT]):
    layer = "stt"
    provider = "openai"
    api_key_field = "openai_api_key"

    def plugin_kwargs(
        self, resolved: ResolvedStt, settings: WorkerSettings
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"model": resolved.model}
        kwargs |= self.language_kwarg(resolved.model, resolved.language)
        return kwargs | self.api_key(settings)

    def create(self, **kwargs: Any) -> stt.STT:
        from livekit.plugins import openai

        return openai.STT(**kwargs)


class OpenAITTS(ProviderSpec[ResolvedTts, tts.TTS]):
    layer = "tts"
    provider = "openai"
    api_key_field = "openai_api_key"

    def plugin_kwargs(
        self, resolved: ResolvedTts, settings: WorkerSettings
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": resolved.model,
            "voice": resolved.voice or DEFAULT_VOICE,
        }
        kwargs |= self.language_kwarg(resolved.model, resolved.language)
        return kwargs | self.api_key(settings)

    def create(self, **kwargs: Any) -> tts.TTS:
        from livekit.plugins import openai

        return openai.TTS(**kwargs)
