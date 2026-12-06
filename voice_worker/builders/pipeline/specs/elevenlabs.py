"""ElevenLabs TTS through ``livekit.plugins.elevenlabs.TTS``.

https://docs.livekit.io/agents/models/tts/elevenlabs/ : ``model``,
``voice_id`` and, for models that take an override, ``language``.
"""

from __future__ import annotations

from typing import Any

from livekit.agents import tts

from voice_worker.builders.pipeline.resolve import ResolvedTts
from voice_worker.builders.pipeline.specs.base import ProviderSpec
from voice_worker.config.settings import WorkerSettings


class ElevenLabsTTS(ProviderSpec[ResolvedTts, tts.TTS]):
    layer = "tts"
    provider = "elevenlabs"
    api_key_field = "eleven_api_key"

    def plugin_kwargs(
        self, resolved: ResolvedTts, settings: WorkerSettings
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"model": resolved.model, "voice_id": resolved.voice}
        kwargs |= self.language_kwarg(resolved.model, resolved.language)
        return kwargs | self.api_key(settings)

    def create(self, **kwargs: Any) -> tts.TTS:
        from livekit.plugins import elevenlabs

        return elevenlabs.TTS(**kwargs)
