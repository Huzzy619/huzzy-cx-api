"""Which spec builds which provider."""

from __future__ import annotations

from typing import Any

from voice_worker.builders.pipeline.errors import PipelineConfigError
from voice_worker.builders.pipeline.specs.anthropic import AnthropicLLM
from voice_worker.builders.pipeline.specs.base import ProviderSpec
from voice_worker.builders.pipeline.specs.cartesia import CartesiaTTS
from voice_worker.builders.pipeline.specs.custom import CustomLLM, CustomSTT, CustomTTS
from voice_worker.builders.pipeline.specs.deepgram import DeepgramSTT
from voice_worker.builders.pipeline.specs.elevenlabs import ElevenLabsTTS
from voice_worker.builders.pipeline.specs.inference import (
    InferenceLLM,
    InferenceSTT,
    InferenceTTS,
)
from voice_worker.builders.pipeline.specs.openai import OpenAILLM, OpenAISTT, OpenAITTS

_PLUGIN_SPECS: dict[str, dict[str, ProviderSpec[Any, Any]]] = {
    "llm": {s.provider: s for s in (OpenAILLM(), AnthropicLLM(), CustomLLM())},
    "stt": {s.provider: s for s in (DeepgramSTT(), OpenAISTT(), CustomSTT())},
    "tts": {
        s.provider: s
        for s in (CartesiaTTS(), ElevenLabsTTS(), OpenAITTS(), CustomTTS())
    },
}
_INFERENCE_SPECS: dict[str, ProviderSpec[Any, Any]] = {
    "llm": InferenceLLM(),
    "stt": InferenceSTT(),
    "tts": InferenceTTS(),
}


def spec_for(layer: str, provider: str, *, mode: str) -> ProviderSpec[Any, Any]:
    plugin = _PLUGIN_SPECS[layer].get(provider)
    # Custom endpoints are always reached directly, even in inference mode.
    if mode == "inference" and (plugin is None or plugin.provider != "custom_openai"):
        return _INFERENCE_SPECS[layer]
    if plugin is None:
        raise PipelineConfigError(f"Unsupported {layer.upper()} provider {provider!r}")

    return plugin


def llm_spec(provider: str, *, mode: str) -> ProviderSpec[Any, Any]:
    return spec_for("llm", provider, mode=mode)


def stt_spec(provider: str, *, mode: str) -> ProviderSpec[Any, Any]:
    return spec_for("stt", provider, mode=mode)


def tts_spec(provider: str, *, mode: str) -> ProviderSpec[Any, Any]:
    return spec_for("tts", provider, mode=mode)
