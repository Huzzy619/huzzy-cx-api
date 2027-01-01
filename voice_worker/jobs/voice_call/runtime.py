"""Phased voice-agent job runtime: prepare -> media/session."""

import asyncio
import inspect
import logging
import time
from dataclasses import dataclass, replace
from typing import Any

from livekit.agents import (
    AgentSession,
    AudioConfig,
    BackgroundAudioPlayer,
    BuiltinAudioClip,
    JobContext,
)

from voice_worker.builders import VoiceAgentContext, VoiceAgentFactory
from voice_worker.builders.agent import KoraVoiceAgent
from voice_worker.builders.agent.scope import apply_scope
from voice_worker.builders.context import CallScope
from voice_worker.builders.tools.idempotency import idempotency_key
from voice_worker.builders.utils import max_call_seconds, resolve_ambient_sound
from voice_worker.call.dtmf import DtmfBuffer
from voice_worker.call.hangup import enforce_max_duration, hang_up
from voice_worker.call.outbound import CALLEE_IDENTITY, place_outbound_call
from voice_worker.call.session_flags import SessionFlags, get_session_flags
from voice_worker.call.silence import build_silence_monitor
from voice_worker.call.takeover import leave_when_a_person_joins
from voice_worker.call.triage import (
    apply_handoff_decision,
    bridge_line,
    should_interrupt_for_handoff,
)
from voice_worker.clients.kora_client import KoraClient
from voice_worker.config.capabilities import resolve_capabilities
from voice_worker.config.constants import TOOL_GET_SUPPORT_CASE
from voice_worker.config.schemas import AgentConfig, parse_agent_config
from voice_worker.config.settings import get_settings
from voice_worker.jobs.job_metadata import resolve_call, simulation_call_metadata
from voice_worker.jobs.voice_call.demo import (
    DemoCall,
    apply_demo,
    demo_call,
    let_visitor_change_voice,
)
from voice_worker.jobs.voice_call.live_lines import attach_live_lines
from voice_worker.jobs.voice_call.observability import attach_session_observability

logger = logging.getLogger(__name__)

# With nobody free, wait before the automatic check tries again: every try sends
# an escalation email and webhook. The agent can still ask for a person any time.
HANDOFF_RETRY_SECONDS = 60
# What the check for "wants a person" reads besides the latest words.
TRIAGE_LINES = 6
TRIAGE_CHARS = 1500


def _wrong_code_note(tries_left: int | None) -> str:
    wrong = (
        "The code the caller typed on the keypad arrived and was checked, but it "
        "is wrong. Tell them it was wrong"
    )

    if tries_left == 0:
        return (
            f"{wrong} and that they have no tries left. Do not ask for a code "
            "again; offer another way to get help."
        )

    if tries_left:
        noun = "try" if tries_left == 1 else "tries"
        return f"{wrong}, that they have {tries_left} {noun} left, and to try again."

    return f"{wrong} and ask them to try again."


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
    agent: KoraVoiceAgent
    room_options: Any
    max_call_duration: int
    ambient_sound: BuiltinAudioClip | None
    flags: SessionFlags
    client: KoraClient
    verified_tools: list[str]
    channel: str = ""
    # {attempt_id, phone_number, trunk_id} when the agent has to dial.
    outbound_call: dict[str, str] | None = None
    context: VoiceAgentContext | None = None
    # Digits to collect from the keypad. 0: nothing to type in.
    keypad_digits: int = 0
    # Set when a visitor on the public home page is calling.
    demo: DemoCall | None = None
    handoff_started: bool = False
    # Earliest time (monotonic) the automatic check may try a handoff again.
    handoff_retry_at: float = 0.0

    @staticmethod
    def _as_str(value: Any) -> str | None:
        return None if value is None else str(value)

    @staticmethod
    def _tool_names(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [str(name) for name in value]

    async def _enforce_max_call_duration(self, ctx: JobContext) -> None:
        ctx.proc.userdata["max_call_task"] = asyncio.create_task(
            enforce_max_duration(
                ctx,
                self.client,
                voice_session_id=self.voice_session_id,
                channel=self.channel,
                seconds=self.max_call_duration,
            )
        )

    def _stand_down(self, ctx: JobContext) -> None:
        """A person has the call: stop everything that could end it."""

        timer = ctx.proc.userdata.get("max_call_task")
        if timer is not None:
            timer.cancel()
        if self.context is not None:
            # Pauses the silence reminders and the silence hang-up.
            self.context.handoff.reserved = True

    def _watch_silence(self, ctx: JobContext) -> None:
        async def _remind() -> None:
            await self.session.generate_reply(
                instructions="The caller has been quiet. Briefly ask whether "
                "they are still there."
            )

        async def _hang_up() -> None:
            logger.info("Silence limit reached; hanging up")
            try:
                await hang_up(
                    ctx,
                    self.client,
                    voice_session_id=self.voice_session_id,
                    channel=self.channel,
                )
            finally:
                ctx.shutdown("silence limit reached")

        monitor = build_silence_monitor(
            self.agent_config,
            _remind,
            _hang_up,
            lambda: bool(self.context and self.context.handoff.reserved),
        )
        if monitor is None:
            return

        self.session.on(
            "user_state_changed",
            lambda event: monitor.on_user_state(str(event.new_state)),
        )

    def _bind_live_controls(self, ctx: JobContext) -> None:
        if self.demo is not None:
            # No keypad codes and no check for handing over: a visitor's call
            # must never reach a person.
            let_visitor_change_voice(ctx.room, self.session, self.demo)
            return

        buffer = DtmfBuffer(length=self.keypad_digits) if self.keypad_digits else None

        @ctx.room.on("sip_dtmf_received")
        def _on_dtmf(event: Any) -> None:
            code = buffer and buffer.push(str(getattr(event, "digit", "")))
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
        """Check a code typed on the keypad and tell the agent the result.

        The agent stops talking first. The code never reaches the model, only whether
        it was right. Once verified, the tools that need it are opened up.
        """

        try:
            self.session.interrupt()
        except Exception:
            logger.exception("Could not interrupt before DTMF verification")

        try:
            result: dict[str, Any] = await self.client.verify_identity(
                voice_session_id=self.voice_session_id,
                factor=code,
                method="dtmf",
                # A new key per entry: typing the same code again is a new try.
                idempotency_key=idempotency_key("dtmf"),
            )
        except Exception:
            logger.exception("DTMF verification failed")
            result = {"status": "failed"}

        status = result.get("status")
        if status == "verified":
            context = self.context
            assert context is not None, "set when the call was prepared"
            context.scope.verified = True
            await apply_scope(context, self.agent)

            outcome = (
                "The caller's keypad code was accepted and they are verified. Tell "
                "them so, do not ask for the code again, and continue with what "
                "they asked for."
            )

            if background := str(result.get("background") or ""):
                await self._remember(background)
        elif status == "failed":
            outcome = _wrong_code_note(result.get("attempts_remaining"))
        else:
            # Another code can't help (unknown caller, verification down, out of
            # attempts): the platform's message says what to offer.
            outcome = str(result.get("message") or "")

        await self._tell_agent(outcome)

    async def _tell_agent(self, note: str) -> None:
        """Give the agent a fact to act on now and remember for the whole call.

        Reply instructions last for one reply, and a caller who talks over that
        reply cancels it. The note in the agent's context outlives it.
        """

        await self._remember(note)
        await self.session.generate_reply(instructions=note, allow_interruptions=True)

    async def _remember(self, note: str) -> None:
        chat_ctx = self.agent.chat_ctx.copy()
        chat_ctx.add_message(role="system", content=note)
        await self.agent.update_chat_ctx(chat_ctx)

    def _said_before(self, transcript: str) -> str:
        """The last few lines, so "yes please" is read with what it answers."""

        history = getattr(self.session, "history", None)
        lines = [
            f"{'Caller' if item.role == 'user' else 'Agent'}: {item.text_content}"
            for item in getattr(history, "items", None) or []
            if getattr(item, "role", "") in {"user", "assistant"}
            and getattr(item, "text_content", None)
        ]
        if lines and lines[-1] == f"Caller: {transcript}":
            lines.pop()

        return "\n".join(lines[-TRIAGE_LINES:])[-TRIAGE_CHARS:]

    async def _triage_transcript(self, transcript: str) -> None:
        """Bring in a person when the caller seems to need one.

        Only one handoff runs at a time. If nobody is free, the agent is told to carry
        on, and the next try waits a little so the caller is not interrupted at every
        sentence.
        """

        if self.handoff_started:
            return

        result = await self.client.triage(
            voice_session_id=self.voice_session_id,
            transcript=transcript,
            history=self._said_before(transcript),
        )

        route = str(result.get("route") or "continue")
        confidence = float(result.get("confidence") or 0)
        if not should_interrupt_for_handoff(route=route, confidence=confidence):
            return
        # Two checks can overlap, so look again now that this one has answered.
        if self.handoff_started or time.monotonic() < self.handoff_retry_at:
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
            outcome = await self.client.request_handoff(
                voice_session_id=self.voice_session_id,
                reason="caller asked for a person",
            )
            if self.context and outcome.get("status") == "AGENT_RESERVED":
                self.context.handoff.reserved = True

            return outcome

        try:
            handed_off = await apply_handoff_decision(
                route=route,
                confidence=confidence,
                interrupt=self.session.interrupt,
                speak=_speak,
                handoff=_handoff,
                line=bridge_line(self.agent_config),
            )
        except Exception:
            logger.exception("Automatic handoff failed")
            handed_off = False

        if handed_off or (self.context and self.context.handoff.reserved):
            return

        self.handoff_started = False
        self.handoff_retry_at = time.monotonic() + HANDOFF_RETRY_SECONDS
        await self._remember(
            "The platform just tried to bring in a colleague and no one is free. "
            "Keep helping the caller yourself. If they ask for a person, tell them "
            "no one is free right now and offer a call back."
        )


def _detect_simulation(ctx: JobContext, metadata: dict[str, Any]) -> SimulationHints:
    """Whether this call is a test, and whether LiveKit Cloud is grading it.

    The simulation API is missing in some SDK versions, so every step is optional.
    """

    simulation = bool(
        metadata.get("simulation")
        or metadata.get("preview")
        or metadata.get("direction") == "interactive"
    )

    # `lk agent simulate` jobs carry a simulation context.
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
    """Apply what the API said for this call and return the tools for a verified caller.

    Until the caller is verified, the agent gets the shorter list.
    """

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
    """Set up everything a call needs before the agent starts.

    Asks the API for the agent's settings, applies any demo or simulation changes,
    then builds the session, the agent and the room options.
    """

    settings = get_settings()
    client = KoraClient(settings)
    ctx.proc.userdata["kora_client"] = client

    room_name = CallRuntimeState._as_str(metadata.get("room_name")) or ctx.room.name
    hints = _detect_simulation(ctx, metadata)
    if hints.cloud_grading:
        metadata = simulation_call_metadata(
            metadata, hints.userdata, room_name=room_name
        )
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
        sip=metadata.get("sip"),
        outbound=metadata.get("outbound"),
        caller_number=CallRuntimeState._as_str(metadata.get("caller_number")) or "",
    )

    config = parse_agent_config(initialised.get("config"))
    verified = _apply_init_overrides(config, initialised)
    demo = demo_call(metadata)
    if demo is not None:
        apply_demo(config, demo)

    voice_session_id = str(initialised["voice_session_id"])
    interaction_id = str(initialised["interaction_id"])
    organisation_id = str(initialised["organisation_id"])

    agent_ctx = VoiceAgentContext(
        organisation_id=organisation_id,
        voice_session_id=voice_session_id,
        interaction_id=interaction_id,
        config=config,
        client=client,
        verified_tools=tuple(verified),
        channel=str(metadata.get("channel") or ""),
        outbound=bool(metadata.get("outbound")),
        integration_tool_specs=list(initialised.get("integration_tool_specs") or []),
        scope=CallScope(verified=bool(initialised.get("customer_verified"))),
    )

    factory = VoiceAgentFactory.from_context(agent_ctx)
    session = factory.build_session()
    agent = factory.build_agent()
    room_options = factory.build_room_options()
    attach_session_observability(session, ctx)
    attach_live_lines(session, client=client, voice_session_id=voice_session_id)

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
        channel=agent_ctx.channel,
        outbound_call=metadata.get("outbound"),
        context=agent_ctx,
        keypad_digits=int(initialised.get("keypad_digits") or 0),
        demo=demo,
    )


async def start_media_and_session(ctx: JobContext, state: CallRuntimeState) -> None:
    logger.info(
        "Starting session (organisation=%s session=%s)",
        state.organisation_id,
        state.voice_session_id,
    )

    room_options = state.room_options

    if state.outbound_call:
        await ctx.connect()
        room_options = replace(room_options, participant_identity=CALLEE_IDENTITY)

    await state.session.start(
        agent=state.agent,
        room=ctx.room,
        room_options=room_options,
    )

    state._bind_live_controls(ctx)

    if state.outbound_call:
        if not await _dial(ctx, state, state.outbound_call):
            return

    # Measured from the answer, not from the ringing.
    await state._enforce_max_call_duration(ctx)
    state._watch_silence(ctx)
    leave_when_a_person_joins(ctx, on_takeover=lambda: state._stand_down(ctx))

    if state.ambient_sound:
        background_audio = BackgroundAudioPlayer(
            ambient_sound=AudioConfig(state.ambient_sound, volume=0.8),
            thinking_sound=[
                AudioConfig(BuiltinAudioClip.KEYBOARD_TYPING, volume=0.7),
                AudioConfig(BuiltinAudioClip.KEYBOARD_TYPING2, volume=0.7),
            ],
        )
        await background_audio.start(room=ctx.room, agent_session=state.session)


async def _dial(ctx: JobContext, state: CallRuntimeState, call: dict[str, str]) -> bool:
    call_config = state.agent_config.call_config
    answered = await place_outbound_call(
        ctx,
        state.session,
        state.client,
        voice_session_id=state.voice_session_id,
        call=call,
        detect_voicemail=bool(call_config and call_config.voice_mail_detection),
        capabilities=resolve_capabilities(get_settings()),
        ringing_duration=call_config.ringing_duration if call_config else None,
        media_encryption=call_config.media_encryption if call_config else None,
    )
    if answered:
        # Recording and disclosure only; the person who answered speaks first.
        await state.agent.open_call(welcome=False)

    return answered


async def run_voice_job(ctx: JobContext, metadata: dict[str, Any]) -> None:
    metadata = await resolve_call(ctx, metadata)
    state = await prepare_context(ctx, metadata)
    await start_media_and_session(ctx, state)
