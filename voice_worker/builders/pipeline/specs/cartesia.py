"""Cartesia TTS through ``livekit.plugins.cartesia.TTS``.

https://docs.livekit.io/agents/models/tts/cartesia/ : ``model``, ``voice``
(a voice id) and ``language`` as a bare code such as ``en``.
"""

from __future__ import annotations

from typing import Any

from livekit.agents import tts

from voice_worker.builders.pipeline.resolve import ResolvedTts
from voice_worker.builders.pipeline.specs.base import ProviderSpec
from voice_worker.config.settings import WorkerSettings


class CartesiaTTS(ProviderSpec[ResolvedTts, tts.TTS]):
    layer = "tts"
    provider = "cartesia"
    api_key_field = "cartesia_api_key"

    def plugin_kwargs(
        self, resolved: ResolvedTts, settings: WorkerSettings
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"model": resolved.model, "voice": resolved.voice}
        kwargs |= self.language_kwarg(resolved.model, resolved.language)
        return kwargs | self.api_key(settings)

    def create(self, **kwargs: Any) -> tts.TTS:
        from livekit.plugins import cartesia

        return cartesia.TTS(**kwargs)
