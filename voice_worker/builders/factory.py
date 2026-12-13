"""Facade that wires context, session, agent, and room builders."""

from typing import Self

from livekit.agents import AgentSession, room_io

from voice_worker.builders.agent import AgentClassBuilder, KoraVoiceAgent
from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.room import RoomOptionsBuilder
from voice_worker.builders.session import SessionBuilder
from voice_worker.config.capabilities import resolve_capabilities
from voice_worker.config.settings import get_settings


class VoiceAgentFactory:
    """Orchestrates voice agent construction from a resolved context."""

    def __init__(self, ctx: VoiceAgentContext) -> None:
        self._ctx = ctx

    @property
    def context(self) -> VoiceAgentContext:
        return self._ctx

    def build_session(self) -> AgentSession:
        return SessionBuilder(self._ctx).build()

    def build_agent(self) -> KoraVoiceAgent:
        return AgentClassBuilder(self._ctx).build()

    def build_room_options(self) -> room_io.RoomOptions:
        settings = get_settings()
        return RoomOptionsBuilder(
            self._ctx.config,
            resolve_capabilities(settings),
            ai_coustics_key=settings.ai_coustics_api_key,
        ).build()

    @classmethod
    def from_context(cls, ctx: VoiceAgentContext) -> Self:
        return cls(ctx)
