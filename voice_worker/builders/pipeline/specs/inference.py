"""Any catalog model served by LiveKit Inference (VOICE_PIPELINE_MODE=inference).

https://docs.livekit.io/agents/models/inference/ : models are addressed as
``provider/model``; STT takes the language as a ``:code`` suffix and
provider-specific options through ``extra_kwargs``.
"""

from __future__ import annotations

from typing import Any

from livekit.agents import inference, llm, stt, tts

from voice_worker.builders.pipeline.errors import PipelineConfigError
from voice_worker.builders.pipeline.resolve import ResolvedLlm, ResolvedStt, ResolvedTts
from voice_worker.builders.pipeline.specs.base import ProviderSpec
from voice_worker.config.settings import WorkerSettings

# How each provider names speaker diarization in ``extra_kwargs``.
_DIARIZATION_KWARGS: dict[str, dict[str, Any]] = {
    "deepgram": {"diarize": True},
    "assemblyai": {"speaker_labels": True},
    "speechmatics": {"diarization": "speaker"},
    "xai": {"diarize": True},
}


def _inference_id(layer: str, resolved: ResolvedLlm | ResolvedStt | ResolvedTts) -> str:
    inference_id = resolved.inference_id
    if not inference_id:
        raise PipelineConfigError(
            f"{layer.upper()} {resolved.provider}/{resolved.model} has no LiveKit "
            "Inference model; set VOICE_PIPELINE_MODE=plugins or choose another model"
        )

    return inference_id


class InferenceLLM(ProviderSpec[ResolvedLlm, llm.LLM]):
    layer = "llm"
    provider = "inference"

    def plugin_kwargs(
        self, resolved: ResolvedLlm, settings: WorkerSettings
    ) -> dict[str, Any]:
        return {"model": _inference_id(self.layer, resolved)}

    def create(self, **kwargs: Any) -> llm.LLM:
        return inference.LLM(**kwargs)


class InferenceSTT(ProviderSpec[ResolvedStt, stt.STT]):
    layer = "stt"
    provider = "inference"

    def plugin_kwargs(
        self, resolved: ResolvedStt, settings: WorkerSettings
    ) -> dict[str, Any]:
        model = _inference_id(self.layer, resolved)
        language = self.language_kwarg(
            resolved.model, resolved.language, provider=resolved.provider
        )
        if language:
            model = f"{model}:{language['language']}"

        kwargs: dict[str, Any] = {"model": model}
        extra = (
            _DIARIZATION_KWARGS.get(resolved.provider) if resolved.diarization else None
        )
        if extra:
            kwargs["extra_kwargs"] = extra

        return kwargs

    def create(self, **kwargs: Any) -> stt.STT:
        if "extra_kwargs" in kwargs:
            return inference.STT(**kwargs)
        return inference.STT.from_model_string(kwargs["model"])


class InferenceTTS(ProviderSpec[ResolvedTts, tts.TTS]):
    layer = "tts"
    provider = "inference"

    def plugin_kwargs(
        self, resolved: ResolvedTts, settings: WorkerSettings
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"model": _inference_id(self.layer, resolved)}

        if resolved.voice:
            kwargs["voice"] = resolved.voice

        kwargs |= self.language_kwarg(
            resolved.model, resolved.language, provider=resolved.provider
        )
        return kwargs

    def create(self, **kwargs: Any) -> tts.TTS:
        return inference.TTS(**kwargs)
