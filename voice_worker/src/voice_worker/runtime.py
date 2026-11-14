"""Phased voice-agent job runtime: prepare -> media/session."""

from __future__ import annotations

import asyncio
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
from voice_worker.dtmf import DtmfBuffer
from voice_worker.kora_client import KoraClient
from voice_worker.observability import attach_session_observability
from voice_worker.schemas import AgentConfig, parse_agent_config
from voice_worker.session_flags import SessionFlags, get_session_flags
from voice_worker.triage import (
    apply_handoff_decision,
    should_interrupt_for_handoff,
)
from voice_worker.verification import unlock_verified_tools

logger = logging.getLogger(__name__)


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
    ambient_sound: str | None
    flags: SessionFlags
    client: KoraClient
    verified_tools: list[str]
    handoff_started: bool = False


def _as_str(value: Any) -> str | None:
    return None if value is None else str(value)


async def prepare_context(
    ctx: JobContext, metadata: dict[str, Any]
) -> CallRuntimeState:
    settings = get_settings()
    client = KoraClient(settings)
    ctx.proc.userdata["kora_client"] = client

    room_name = _as_str(metadata.get("room_name")) or ctx.room.name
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
    if sim_ctx is not None:
        simulation = True
        userdata = {}
        if hasattr(sim_ctx, "userdata"):
            try:
                userdata = sim_ctx.userdata() or {}
            except Exception:
                userdata = {}
        ctx.proc.userdata["simulation_userdata"] = userdata
        ctx.proc.userdata["cloud_grading"] = True

    initialised = await client.initialize_session(
        provider_connection_id=_as_str(metadata.get("provider_connection_id"))
        or room_name,
        provider_call_id=_as_str(metadata.get("provider_call_id")) or room_name,
        room_name=room_name,
        language=metadata.get("language"),
        voice_agent_version_id=_as_str(metadata.get("voice_agent_version_id")),
        voice_agent_id=_as_str(metadata.get("voice_agent_id")),
        simulation=simulation,
    )

    config = parse_agent_config(initialised.get("config"))
    verified = _tool_names(initialised.get("verified_tools")) or list(config.tools)
    unverified = _tool_names(initialised.get("unverified_tools"))
    if not unverified:
        unverified = [
            name
            for name in verified
            if name not in {"get_transaction_status", "get_support_case"}
        ]
    config.tools = (
        verified if initialised.get("customer_verified") else unverified
    )
    if initialised.get("greeting"):
        config.greeting = str(initialised["greeting"])
    if initialised.get("language"):
        config.language = str(initialised["language"])
    if initialised.get("model"):
        config.model = str(initialised["model"])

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
    flags["organisation_id"] = organisation_id
    flags["voice_session_id"] = voice_session_id
    flags["interaction_id"] = interaction_id
    flags["agent_config"] = config.model_dump(mode="json")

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


async def _enforce_max_call_duration(ctx: JobContext, seconds: int) -> None:
    async def _timer() -> None:
        await asyncio.sleep(seconds)
        logger.info("Max call duration of %ss reached; shutting down", seconds)
        ctx.shutdown()

    ctx.proc.userdata["max_call_task"] = asyncio.create_task(_timer())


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
    _bind_live_controls(ctx, state)

    await _enforce_max_call_duration(ctx, state.max_call_duration)

    if state.ambient_sound:
        background_audio = BackgroundAudioPlayer(
            ambient_sound=AudioConfig(state.ambient_sound, volume=0.8),
            thinking_sound=[
                AudioConfig(BuiltinAudioClip.KEYBOARD_TYPING, volume=0.7),
                AudioConfig(BuiltinAudioClip.KEYBOARD_TYPING2, volume=0.7),
            ],
        )
        await background_audio.start(room=ctx.room, agent_session=state.session)

    await state.session.generate_reply(
        instructions="Greet the caller and offer your assistance."
    )


def _tool_names(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(name) for name in value]


def _bind_live_controls(ctx: JobContext, state: CallRuntimeState) -> None:
    buffer = DtmfBuffer()

    @ctx.room.on("sip_dtmf_received")
    def _on_dtmf(event: Any) -> None:
        code = buffer.push(str(getattr(event, "digit", "")))
        if code:
            asyncio.create_task(_submit_dtmf(state, code))

    @state.session.on("user_input_transcribed")
    def _on_transcript(event: Any) -> None:
        if not getattr(event, "is_final", False):
            return
        transcript = str(getattr(event, "transcript", "") or "").strip()
        if transcript:
            asyncio.create_task(_triage_transcript(state, transcript))


async def _submit_dtmf(state: CallRuntimeState, code: str) -> None:
    try:
        state.session.interrupt()
    except Exception:
        logger.exception("Could not interrupt before DTMF verification")
    try:
        result = await state.client.verify_identity(
            voice_session_id=state.voice_session_id,
            factor=code,
            method="dtmf",
            idempotency_key=f"dtmf:{state.voice_session_id}:{code}",
        )
    except Exception:
        logger.exception("DTMF verification failed")
        result = {"status": "failed"}
    if result.get("status") == "verified":
        from voice_worker.builders.context import VoiceAgentContext

        context = VoiceAgentContext(
            organisation_id=state.organisation_id,
            voice_session_id=state.voice_session_id,
            interaction_id=state.interaction_id,
            config=state.agent_config,
            client=state.client,
            verified_tools=tuple(state.verified_tools),
        )
        tools = FunctionToolsBuilder(context, allowed=state.verified_tools).build()
        await unlock_verified_tools(state.agent, tools)
        await state.session.generate_reply(
            instructions="The verification code was accepted. Continue helping.",
            allow_interruptions=True,
        )
        return
    await state.session.generate_reply(
        instructions="The verification code was not accepted. Ask them to try again.",
        allow_interruptions=True,
    )


async def _triage_transcript(state: CallRuntimeState, transcript: str) -> None:
    if state.handoff_started:
        return
    result = await state.client.triage(
        voice_session_id=state.voice_session_id,
        transcript=transcript,
    )
    route = str(result.get("route") or "continue")
    confidence = float(result.get("confidence") or 0)
    if not should_interrupt_for_handoff(route=route, confidence=confidence):
        return
    state.handoff_started = True

    async def _speak(text: str) -> None:
        say = getattr(state.session, "say", None)
        if callable(say):
            await say(text, allow_interruptions=False)
            return
        await state.session.generate_reply(
            instructions=text, allow_interruptions=False
        )

    async def _handoff() -> dict:
        return await state.client.request_handoff(
            voice_session_id=state.voice_session_id,
            reason="caller asked for a person",
        )

    await apply_handoff_decision(
        route=route,
        confidence=confidence,
        interrupt=state.session.interrupt,
        speak=_speak,
        handoff=_handoff,
    )


async def run_voice_job(ctx: JobContext, metadata: dict[str, Any]) -> None:
    state = await prepare_context(ctx, metadata)
    await start_media_and_session(ctx, state)
