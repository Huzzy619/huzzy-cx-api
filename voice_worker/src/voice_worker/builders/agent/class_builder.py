"""Builds the LiveKit :class:`Agent` for a Kora CX voice session.

The agent reads its instructions and tools from the platform config delivered
during session initialisation. It adds no business logic of its own.
"""

from __future__ import annotations

import logging
from typing import Any

from livekit.agents import Agent

from voice_worker.builders.agent.instructions import InstructionsBuilder
from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.tools import FunctionToolsBuilder

logger = logging.getLogger(__name__)


class KoraVoiceAgent(Agent):
    """A config-driven agent whose tools all route through the platform."""

    def __init__(self, ctx: VoiceAgentContext) -> None:
        self._ctx = ctx
        tools = FunctionToolsBuilder(ctx).build()
        super().__init__(
            instructions=InstructionsBuilder(ctx.config).build(),
            tools=tools or None,
        )

    async def on_enter(self) -> None:
        config = self._ctx.config
        started_egress = False

        # Start egress before TTS/LLM so browser sims still record when LiveKit
        # Inference credentials are unavailable (local self-hosted).
        if config.simulation_recording or config.recording_required:
            try:
                await self._ctx.client.start_egress(
                    voice_session_id=self._ctx.voice_session_id
                )
                started_egress = True
            except Exception:  # noqa: BLE001
                logger.exception("Failed to start egress for recording policy")

        if config.read_recording_disclosure and config.recording_disclosure:
            try:
                await self.session.say(
                    config.recording_disclosure, allow_interruptions=False
                )
            except Exception:  # noqa: BLE001
                logger.exception("Failed to speak recording disclosure")
            if not started_egress:
                try:
                    await self._ctx.client.start_egress(
                        voice_session_id=self._ctx.voice_session_id
                    )
                    started_egress = True
                except Exception:  # noqa: BLE001
                    logger.exception("Failed to start egress after disclosure")

        welcome = config.welcome_config
        if welcome and not welcome.user_speak_first:
            try:
                if welcome.message:
                    await self.session.say(welcome.message)
                else:
                    await self.session.generate_reply(
                        instructions="Greet the caller with a warm welcome."
                    )
            except Exception:  # noqa: BLE001
                logger.exception("Failed to deliver welcome turn")


class AgentClassBuilder:
    def __init__(self, ctx: VoiceAgentContext) -> None:
        self._ctx = ctx

    def build(self) -> Agent:
        agent = KoraVoiceAgent(self._ctx)
        logger.info(
            "Built agent for organisation=%s session=%s (tools=%d)",
            self._ctx.organisation_id,
            self._ctx.voice_session_id,
            len(self._ctx.config.tools),
        )
        return agent


def build_agent(ctx: VoiceAgentContext) -> Agent:
    return AgentClassBuilder(ctx).build()


__all__: list[Any] = ["AgentClassBuilder", "KoraVoiceAgent", "build_agent"]
