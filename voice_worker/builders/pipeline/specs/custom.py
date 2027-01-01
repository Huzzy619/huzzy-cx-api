"""Custom endpoints (OpenAI-compatible or raw audio, e.g. on RunPod).

The endpoint's own settings (``CUSTOM_ENDPOINTS``) say what it accepts:
``languages`` and ``features`` play the catalog's part for it.
"""

from __future__ import annotations

from typing import Any

from livekit.agents import llm, stt, tts

from voice_worker.builders.pipeline.custom.providers import (
    resolve_custom_llm,
    resolve_custom_stt,
    resolve_custom_tts,
)
from voice_worker.builders.pipeline.errors import PipelineConfigError
from voice_worker.builders.pipeline.resolve import (
    CUSTOM_PROVIDER,
    ResolvedLlm,
    ResolvedStt,
    ResolvedTts,
)
from voice_worker.builders.pipeline.specs.base import ProviderSpec
from voice_worker.config.settings import WorkerSettings


def _unknown(layer: str, endpoint_id: str | None) -> PipelineConfigError:
    return PipelineConfigError(
        f"Unknown custom {layer.upper()} endpoint {endpoint_id!r}: "
        "add it to CUSTOM_ENDPOINTS on the voice worker"
    )


class CustomLLM(ProviderSpec[ResolvedLlm, llm.LLM]):
    layer = "llm"
    provider = CUSTOM_PROVIDER

    def plugin_kwargs(
        self, resolved: ResolvedLlm, settings: WorkerSettings
    ) -> dict[str, Any]:
        return {
            "endpoint_id": resolved.custom_endpoint_id or resolved.model,
            "model": resolved.model or None,
            "temperature": resolved.temperature,
        }

    def create(self, **kwargs: Any) -> llm.LLM:
        endpoint_id = kwargs.pop("endpoint_id")
        built = resolve_custom_llm(endpoint_id, **kwargs)
        if built is None:
            raise _unknown(self.layer, endpoint_id)

        return built


class CustomSTT(ProviderSpec[ResolvedStt, stt.STT]):
    layer = "stt"
    provider = CUSTOM_PROVIDER

    def plugin_kwargs(
        self, resolved: ResolvedStt, settings: WorkerSettings
    ) -> dict[str, Any]:
        return {
            "endpoint_id": resolved.custom_endpoint_id or resolved.model,
            "language": resolved.language,
        }

    def create(self, **kwargs: Any) -> stt.STT:
        endpoint_id = kwargs.pop("endpoint_id")
        built = resolve_custom_stt(endpoint_id, **kwargs)
        if built is None:
            raise _unknown(self.layer, endpoint_id)

        return built


class CustomTTS(ProviderSpec[ResolvedTts, tts.TTS]):
    layer = "tts"
    provider = CUSTOM_PROVIDER

    def plugin_kwargs(
        self, resolved: ResolvedTts, settings: WorkerSettings
    ) -> dict[str, Any]:
        return {
            "endpoint_id": resolved.custom_endpoint_id or resolved.model,
            "voice": resolved.voice or None,
        }

    def create(self, **kwargs: Any) -> tts.TTS:
        endpoint_id = kwargs.pop("endpoint_id")
        built = resolve_custom_tts(endpoint_id, **kwargs)
        if built is None:
            raise _unknown(self.layer, endpoint_id)

        return built
