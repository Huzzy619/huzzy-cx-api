"""Phased voice-agent job runtime: prepare -> media/session."""

import asyncio
import inspect
import logging
from dataclasses import dataclass
from typing import Any

from livekit.agents import (
    Agent,
    AgentSession,
    AudioConfig,
    BackgroundAudioPlayer,
    BuiltinAudioClip,
    JobContext,
)

from voice_worker.builders import VoiceAgentContext, VoiceAgentFactory
from voice_worker.builders.tools.functions import FunctionToolsBuilder
from voice_worker.builders.utils import max_call_seconds, resolve_ambient_sound
from voice_worker.config import get_settings
from voice_worker.constants import TOOL_GET_SUPPORT_CASE
from voice_worker.dtmf import DtmfBuffer
from voice_worker.kora_client import KoraClient
from voice_worker.observability import attach_session_observability
from voice_worker.schemas import AgentConfig, parse_agent_config
from voice_worker.session_flags import SessionFlags, get_session_flags
from voice_worker.triage import apply_handoff_decision, should_interrupt_for_handoff
from voice_worker.verification import unlock_verified_tools

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SimulationHints:
    simulation: bool
    userdata: dict[str, Any]
    cloud_grading: bool


@dataclass
class CallRuntimeState:
    voice_session_id: str
    interaction_id: str
    organisation_id: str
    agent_config: AgentConfig
    session: AgentSession
    agent: Agent
    room_options: Any
    max_call_duration: int
    ambient_sound: BuiltinAudioClip | None
    flags: SessionFlags
    client: KoraClient
    verified_tools: list[str]
    handoff_started: bool = False

    @staticmethod
    def _as_str(value: Any) -> str | None:
        return None if value is None else str(value)

    @staticmethod
    def _tool_names(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [str(name) for name in value]

    async def _enforce_max_call_duration(self, ctx: JobContext) -> None:
        async def _timer() -> None:
            await asyncio.sleep(self.max_call_duration)
            logger.info(
                "Max call duration of %ss reached; shutting down",
                self.max_call_duration,
            )
            ctx.shutdown()

        ctx.proc.userdata["max_call_task"] = asyncio.create_task(_timer())

    def _bind_live_controls(self, ctx: JobContext) -> None:
        buffer = DtmfBuffer()

        @ctx.room.on("sip_dtmf_received")
        def _on_dtmf(event: Any) -> None:
            code = buffer.push(str(getattr(event, "digit", "")))
            if code:
                asyncio.create_task(self._submit_dtmf(code))

        @self.session.on("user_input_transcribed")
        def _on_transcript(event: Any) -> None:
            if not getattr(event, "is_final", False):
                return
            transcript = str(getattr(event, "transcript", "") or "").strip()
            if transcript:
                asyncio.create_task(self._triage_transcript(transcript))

    async def _submit_dtmf(self, code: str) -> None:
        try:
            self.session.interrupt()
        except Exception:
            logger.exception("Could not interrupt before DTMF verification")
        try:
            result = await self.client.verify_identity(
                voice_session_id=self.voice_session_id,
                factor=code,
                method="dtmf",
                idempotency_key=f"dtmf:{self.voice_session_id}:{code}",
            )
        except Exception:
            logger.exception("DTMF verification failed")
            result = {"status": "failed"}
        if result.get("status") == "verified":
            context = VoiceAgentContext(
                organisation_id=self.organisation_id,
                voice_session_id=self.voice_session_id,
                interaction_id=self.interaction_id,
                config=self.agent_config,
                client=self.client,
                verified_tools=tuple(self.verified_tools),
            )
            tools = FunctionToolsBuilder(context, allowed=self.verified_tools).build()
            await unlock_verified_tools(self.agent, tools)
            await self.session.generate_reply(
                instructions="The verification code was accepted. Continue helping.",
                allow_interruptions=True,
            )
            return
        await self.session.generate_reply(
            instructions=(
                "The verification code was not accepted. Ask them to try again."
            ),
            allow_interruptions=True,
        )

    async def _triage_transcript(self, transcript: str) -> None:
        if self.handoff_started:
            return
        result = await self.client.triage(
            voice_session_id=self.voice_session_id,
            transcript=transcript,
        )
        route = str(result.get("route") or "continue")
        confidence = float(result.get("confidence") or 0)
        if not should_interrupt_for_handoff(route=route, confidence=confidence):
            return
        self.handoff_started = True

        async def _speak(text: str) -> None:
            say = getattr(self.session, "say", None)
            if callable(say):
                spoken = say(text, allow_interruptions=False)
                if inspect.isawaitable(spoken):
                    await spoken
                return
            await self.session.generate_reply(
                instructions=text, allow_interruptions=False
            )

        async def _handoff() -> dict:
            return await self.client.request_handoff(
                voice_session_id=self.voice_session_id,
                reason="caller asked for a person",
            )

        await apply_handoff_decision(
            route=route,
            confidence=confidence,
            interrupt=self.session.interrupt,
            speak=_speak,
            handoff=_handoff,
        )


def _detect_simulation(ctx: JobContext, metadata: dict[str, Any]) -> SimulationHints:
    simulation = bool(
        metadata.get("simulation")
        or metadata.get("preview")
        or metadata.get("direction") == "interactive"
    )
    # LiveKit Cloud Agent Simulations attach a simulation context when present.
    sim_ctx = None
    if hasattr(ctx, "simulation_context"):
        try:
            sim_ctx = ctx.simulation_context()
        except Exception:
            sim_ctx = None
    if sim_ctx is None:
        return SimulationHints(simulation=simulation, userdata={}, cloud_grading=False)

    userdata: dict[str, Any] = {}
    if hasattr(sim_ctx, "userdata"):
        try:
            userdata = sim_ctx.userdata() or {}
        except Exception:
            userdata = {}
    return SimulationHints(simulation=True, userdata=userdata, cloud_grading=True)


def _apply_init_overrides(
    config: AgentConfig, initialised: dict[str, Any]
) -> list[str]:
    verified = CallRuntimeState._tool_names(initialised.get("verified_tools")) or list(
        config.tools
    )
    unverified = CallRuntimeState._tool_names(initialised.get("unverified_tools"))
    if not unverified:
        unverified = [name for name in verified if name != TOOL_GET_SUPPORT_CASE]
    config.tools = verified if initialised.get("customer_verified") else unverified
    if initialised.get("greeting"):
        config.greeting = str(initialised["greeting"])
    if initialised.get("language"):
        config.language = str(initialised["language"])
    if initialised.get("model"):
        config.model = str(initialised["model"])
    return verified


def _populate_session_flags(
    flags: SessionFlags,
    *,
    organisation_id: str,
    voice_session_id: str,
    interaction_id: str,
    config: AgentConfig,
) -> None:
    flags["organisation_id"] = organisation_id
    flags["voice_session_id"] = voice_session_id
    flags["interaction_id"] = interaction_id
    flags["agent_config"] = config.model_dump(mode="json")


async def prepare_context(
    ctx: JobContext, metadata: dict[str, Any]
) -> CallRuntimeState:
    settings = get_settings()
    client = KoraClient(settings)
    ctx.proc.userdata["kora_client"] = client

    room_name = CallRuntimeState._as_str(metadata.get("room_name")) or ctx.room.name
    hints = _detect_simulation(ctx, metadata)
    if hints.cloud_grading:
        ctx.proc.userdata["simulation_userdata"] = hints.userdata
        ctx.proc.userdata["cloud_grading"] = True

    initialised = await client.initialize_session(
        provider_connection_id=CallRuntimeState._as_str(
            metadata.get("provider_connection_id")
        )
        or room_name,
        provider_call_id=CallRuntimeState._as_str(metadata.get("provider_call_id"))
        or room_name,
        room_name=room_name,
        language=metadata.get("language"),
        voice_agent_version_id=CallRuntimeState._as_str(
            metadata.get("voice_agent_version_id")
        ),
        voice_agent_id=CallRuntimeState._as_str(metadata.get("voice_agent_id")),
        simulation=hints.simulation,
    )

    config = parse_agent_config(initialised.get("config"))
    verified = _apply_init_overrides(config, initialised)

    voice_session_id = str(initialised["voice_session_id"])
    interaction_id = str(initialised["interaction_id"])
    organisation_id = str(initialised["organisation_id"])
    noise = str(initialised.get("noise_cancellation") or "BVCTelephony")

    agent_ctx = VoiceAgentContext(
        organisation_id=organisation_id,
        voice_session_id=voice_session_id,
        interaction_id=interaction_id,
        config=config,
        client=client,
        verified_tools=tuple(verified),
        noise_cancellation=noise,
    )
    factory = VoiceAgentFactory.from_context(agent_ctx)
    session = factory.build_session()
    agent = factory.build_agent()
    room_options = factory.build_room_options()
    attach_session_observability(session, ctx)

    flags = get_session_flags(ctx)
    _populate_session_flags(
        flags,
        organisation_id=organisation_id,
        voice_session_id=voice_session_id,
        interaction_id=interaction_id,
        config=config,
    )

    return CallRuntimeState(
        voice_session_id=voice_session_id,
        interaction_id=interaction_id,
        organisation_id=organisation_id,
        agent_config=config,
        session=session,
        agent=agent,
        room_options=room_options,
        max_call_duration=max_call_seconds(config),
        ambient_sound=resolve_ambient_sound(config),
        flags=flags,
        client=client,
        verified_tools=verified,
    )


async def start_media_and_session(ctx: JobContext, state: CallRuntimeState) -> None:
    logger.info(
        "Starting session (organisation=%s session=%s)",
        state.organisation_id,
        state.voice_session_id,
    )

    await state.session.start(
        agent=state.agent,
        room=ctx.room,
        room_options=state.room_options,
    )
    state._bind_live_controls(ctx)

    await state._enforce_max_call_duration(ctx)

    if state.ambient_sound:
        background_audio = BackgroundAudioPlayer(
            ambient_sound=AudioConfig(state.ambient_sound, volume=0.8),
            thinking_sound=[
                AudioConfig(BuiltinAudioClip.KEYBOARD_TYPING, volume=0.7),
                AudioConfig(BuiltinAudioClip.KEYBOARD_TYPING2, volume=0.7),
            ],
        )
        await background_audio.start(room=ctx.room, agent_session=state.session)


async def run_voice_job(ctx: JobContext, metadata: dict[str, Any]) -> None:
    state = await prepare_context(ctx, metadata)
    await start_media_and_session(ctx, state)
