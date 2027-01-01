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
from voice_worker.builders.pipeline.components.vad import build_vad
from voice_worker.builders.utils import resolve_language, resolve_user_away_timeout
from voice_worker.config.capabilities import resolve_capabilities
from voice_worker.config.constants import MAX_TOOL_STEPS
from voice_worker.config.settings import get_settings

logger = logging.getLogger(__name__)


class SessionBuilder:
    def __init__(self, ctx: VoiceAgentContext) -> None:
        self._ctx = ctx

    def build(self) -> AgentSession:
        config = self._ctx.config
        loaded_vad = build_vad()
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
        # LiveKit stops a turn's tool chain after this many calls (default 3).
        session_kwargs["max_tool_steps"] = MAX_TOOL_STEPS

        llm = session_kwargs["llm"]
        logger.info(
            "Built AgentSession for organisation=%s session=%s (language=%s, model=%s)",
            self._ctx.organisation_id,
            self._ctx.voice_session_id,
            resolve_language(config),
            # The model actually built: after a fallback it is not the configured one.
            f"{getattr(llm, 'provider', '')}/{getattr(llm, 'model', '')}",
        )

        return AgentSession(**session_kwargs)
