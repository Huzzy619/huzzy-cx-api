"""Deepgram STT (Nova models) through ``livekit.plugins.deepgram.STT``.

https://docs.livekit.io/agents/models/stt/deepgram/ : ``model``,
``language`` (Deepgram's own codes, e.g. ``en`` or ``en-US``),
``enable_diarization``. Flux models need ``STTv2`` and are not offered yet.
"""

from __future__ import annotations

from typing import Any

from livekit.agents import stt

from voice_worker.builders.pipeline.resolve import ResolvedStt
from voice_worker.builders.pipeline.specs.base import ProviderSpec
from voice_worker.config.settings import WorkerSettings


class DeepgramSTT(ProviderSpec[ResolvedStt, stt.STT]):
    layer = "stt"
    provider = "deepgram"
    api_key_field = "deepgram_api_key"

    def plugin_kwargs(
        self, resolved: ResolvedStt, settings: WorkerSettings
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"model": resolved.model}
        kwargs |= self.language_kwarg(resolved.model, resolved.language)

        if resolved.diarization:
            kwargs["enable_diarization"] = True

        return kwargs | self.api_key(settings)

    def create(self, **kwargs: Any) -> stt.STT:
        from livekit.plugins import deepgram

        return deepgram.STT(**kwargs)
