"""Anthropic LLM through ``livekit.plugins.anthropic``."""

from __future__ import annotations

from typing import Any

from livekit.agents import llm
from livekit.agents.utils import is_given

from voice_worker.builders.pipeline.resolve import ResolvedLlm
from voice_worker.builders.pipeline.specs.base import ProviderSpec
from voice_worker.config.settings import WorkerSettings

# Claude thinks at "high" effort unless told otherwise, which keeps a caller
# waiting. Low matches what the OpenAI models get here.
EFFORT = "low"
# Thinking counts towards the limit; the plugin's 1024 could cut a reply short.
MAX_TOKENS = 4096
# Claude refuses a conversation that ends on the agent's own words, as it does
# after a silence or a line spoken by a tool.
NOTHING_SAID_SINCE = "(The caller has not said anything since.)"


def end_on_the_caller(chat_ctx: llm.ChatContext) -> llm.ChatContext:
    """The same conversation, never ending on an assistant turn."""

    messages, _ = chat_ctx.to_provider_format(format="anthropic")
    if not messages or messages[-1]["role"] != "assistant":
        return chat_ctx

    out = chat_ctx.copy()
    out.add_message(role="user", content=NOTHING_SAID_SINCE)

    return out


def _voice_llm(**kwargs: Any) -> llm.LLM:
    from livekit.plugins import anthropic

    class VoiceClaude(anthropic.LLM):
        # ``**options`` passes on whatever the plugin's own signature takes.
        def chat(  # pyright: ignore[reportIncompatibleMethodOverride]
            self, *, chat_ctx: llm.ChatContext, **options: Any
        ) -> llm.LLMStream:
            extra = options.pop("extra_kwargs", None)
            extra = dict(extra) if is_given(extra) and extra else {}
            extra.setdefault("output_config", {"effort": EFFORT})

            return super().chat(
                chat_ctx=end_on_the_caller(chat_ctx), extra_kwargs=extra, **options
            )

    return VoiceClaude(**kwargs)


class AnthropicLLM(ProviderSpec[ResolvedLlm, llm.LLM]):
    """Claude 5.5 models think adaptively and refuse a sampling temperature,
    so none is sent; the plugin sends one only when it is given.

    Caching reuses the prompt, tools and history between turns, which makes
    replies start sooner.
    """

    layer = "llm"
    provider = "anthropic"
    api_key_field = "anthropic_api_key"

    def plugin_kwargs(
        self, resolved: ResolvedLlm, settings: WorkerSettings
    ) -> dict[str, Any]:
        return {
            "model": resolved.model,
            "caching": "ephemeral",
            "max_tokens": MAX_TOKENS,
        } | self.api_key(settings)

    def create(self, **kwargs: Any) -> llm.LLM:
        return _voice_llm(**kwargs)
