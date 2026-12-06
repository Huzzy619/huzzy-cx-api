"""Anthropic LLM through ``livekit.plugins.anthropic``."""

from __future__ import annotations

from typing import Any

from livekit.agents import llm

from voice_worker.builders.pipeline.resolve import ResolvedLlm
from voice_worker.builders.pipeline.specs.base import ProviderSpec
from voice_worker.config.settings import WorkerSettings


class AnthropicLLM(ProviderSpec[ResolvedLlm, llm.LLM]):
    """Claude 5.5 models think adaptively and refuse a sampling temperature,
    so none is sent; the plugin sends one only when it is given."""

    layer = "llm"
    provider = "anthropic"
    api_key_field = "anthropic_api_key"

    def plugin_kwargs(
        self, resolved: ResolvedLlm, settings: WorkerSettings
    ) -> dict[str, Any]:
        return {"model": resolved.model} | self.api_key(settings)

    def create(self, **kwargs: Any) -> llm.LLM:
        from livekit.plugins import anthropic

        return anthropic.LLM(**kwargs)
