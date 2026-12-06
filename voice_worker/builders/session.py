"""AgentSession builder - composes pipeline components and session options."""

import logging
from typing import Any

from livekit.agents import AgentSession

from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.pipeline import (
    LLMBuilder,
    STTBuilder,
    TTSBuilder,
    TurnHandlingBuilder,
)
from voice_worker.builders.utils import resolve_language, resolve_user_away_timeout
from voice_worker.config.capabilities import resolve_capabilities
from voice_worker.config.constants import DEFAULT_LLM
from voice_worker.config.settings import get_settings

logger = logging.getLogger(__name__)


class SessionBuilder:
    def __init__(self, ctx: VoiceAgentContext) -> None:
        self._ctx = ctx

    def build(self) -> AgentSession:
        from livekit.plugins import silero

        config = self._ctx.config
        loaded_vad = silero.VAD.load()
        session_kwargs: dict[str, Any] = {
            "stt": STTBuilder(config, vad_instance=loaded_vad).build(),
            "llm": LLMBuilder(self._ctx).build(),
            "tts": TTSBuilder(config).build(),
            "vad": loaded_vad,
            "turn_handling": TurnHandlingBuilder(
                config, resolve_capabilities(get_settings())
            ).build(),
        }

        # Passed even when None, which turns the SDK's 15 s default off.
        session_kwargs["user_away_timeout"] = resolve_user_away_timeout(config)

        logger.info(
            "Built AgentSession for organisation=%s session=%s (language=%s, model=%s)",
            self._ctx.organisation_id,
            self._ctx.voice_session_id,
            resolve_language(config),
            config.model or DEFAULT_LLM,
        )
        return AgentSession(**session_kwargs)
