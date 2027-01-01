"""Ask Kora voice mode and dictation (AK14, AK15).

The app dispatches this worker with ``mode: assistant`` or ``mode: dictation``.

``assistant`` is Kora's ears and mouth and nothing else (ASK-VOICE-01). It runs
speech-to-text, turn detection and text-to-speech with **no language model**:

- When the user finishes speaking it sends the text to the app (topic
  ``kora.voice.turn``). The app puts it in the Ask Kora chat.
- The app sends the reply back as text streams (topic ``kora.voice.say``) and
  the worker speaks them in order.
- RPC ``kora.voice.stop`` stops speaking and drops what is queued;
  ``kora.voice.mute`` stops and resumes listening.
- RPC ``kora.voice.background`` (``on`` / ``off``) tells the worker the app is
  in the background or a hidden tab (AK20). A backgrounded session may stay
  quiet for longer before it ends, because the user is not looking at it.

The worker holds no user token and reads no tenant data (ASK-VOICE-02).

``dictation`` turns the user's speech into LiveKit's standard ``lk.transcription``
streams and speaks nothing.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time
import uuid
from typing import Any

from livekit import rtc
from livekit.agents import (
    Agent,
    AgentSession,
    AutoSubscribe,
    TurnHandlingOptions,
    inference,
)
from livekit.agents.voice.background_audio import (
    AudioConfig,
    BackgroundAudioPlayer,
    BuiltinAudioClip,
)

from voice_worker.config.settings import get_settings
from voice_worker.jobs.people.transcribe import should_transcribe, transcribe_track

logger = logging.getLogger(__name__)

ASSISTANT_MODE = "assistant"
DICTATION_MODE = "dictation"
TURN_TOPIC = "kora.voice.turn"
SAY_TOPIC = "kora.voice.say"
STOP_METHOD = "kora.voice.stop"
MUTE_METHOD = "kora.voice.mute"
BACKGROUND_METHOD = "kora.voice.background"
THINKING_METHOD = "kora.voice.thinking"

# The user stops talking and nothing happens for this long: leave (ASK-VOICE-14).
IDLE_SECONDS = 120.0
# The app is backgrounded: the user may have locked the phone and be walking
# about with the conversation going, so silence is allowed for longer, but not
# for ever (AK20). A spoken notice counts as activity and starts the clock again.
BACKGROUND_IDLE_SECONDS = 15 * 60.0
HARD_CAP_SECONDS = 30 * 60.0
DICTATION_CAP_SECONDS = 10 * 60.0


def THINKING_SOUND() -> AudioConfig:
    """A soft typing loop: quiet enough to sit under the user's own thoughts."""

    return AudioConfig(
        BuiltinAudioClip.KEYBOARD_TYPING, volume=0.3, fade_in=0.4, fade_out=0.3
    )


def is_assistant_job(metadata: dict[str, Any]) -> bool:
    return metadata.get("mode") in (ASSISTANT_MODE, DICTATION_MODE)


def turn_payload(turn_id: str, text: str) -> str:
    return json.dumps({"turn_id": turn_id, "text": text})


def is_blank_turn(text: str) -> bool:
    """Nothing worth sending: empty or only punctuation."""

    return not any(character.isalnum() for character in text)


class VoiceBridge:
    """What the app and the speech session say to each other.

    Kept apart from LiveKit's job plumbing so it can be tested with fakes.
    """

    def __init__(self, room: Any, session: Any, sounds: Any = None) -> None:
        self.room = room
        self.session = session
        # Plays the "working on it" sound; None in tests and dictation.
        self.sounds = sounds
        self._thinking: Any = None
        self.muted = False
        self.background = False
        self._speaking: list[Any] = []
        self.last_activity = time.monotonic()

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    def idle_limit(self, foreground: float, background: float) -> float:
        """How long a silent session may last, given where the app is."""

        return background if self.background else foreground

    def set_background(self, background: bool) -> None:
        """The app moved to or from the background. Coming back counts as
        activity, so a session is not cut the moment the user returns."""

        self.background = background
        self.touch()

    async def publish_turn(self, text: str) -> None:
        """The user finished speaking: hand the words to the app."""

        text = text.strip()
        if self.muted or is_blank_turn(text):
            return

        self.touch()
        await self.room.local_participant.send_text(
            turn_payload(uuid.uuid4().hex, text), topic=TURN_TOPIC
        )

    def speak(self, reader: Any) -> None:
        """Speak a reply as it arrives. Replies queue in the order they came."""

        self.touch()
        self.set_thinking(False)
        handle = self.session.say(reader, add_to_chat_ctx=False)
        self._speaking = [h for h in self._speaking if not h.done()] + [handle]

    def set_thinking(self, thinking: bool) -> None:
        """Fill the wait while Kora looks something up with a quiet typing
        sound. It fades out when the answer starts, or when told to stop."""

        if self._thinking is not None:
            self._thinking.stop()
            self._thinking = None
        if thinking and self.sounds is not None and not self.muted:
            self._thinking = self.sounds.play(THINKING_SOUND(), loop=True)

    def stop_speaking(self) -> None:
        """The user talked over Kora, or pressed stop: drop everything queued."""

        for handle in self._speaking:
            if not handle.done():
                handle.interrupt()
        self._speaking = []

    def set_muted(self, muted: bool) -> None:
        self.muted = muted

        if muted:
            self.stop_speaking()

        self.session.input.set_audio_enabled(not muted)

    def register(self) -> None:
        """Wire the topics and methods the app uses."""

        def on_say(reader: Any, _identity: str) -> None:
            self.speak(reader)

        async def on_thinking(data: Any) -> str:
            self.set_thinking(str(getattr(data, "payload", "")).strip() == "on")
            return "ok"

        async def on_stop(_data: Any) -> str:
            self.set_thinking(False)
            self.stop_speaking()
            return "ok"

        async def on_mute(data: Any) -> str:
            self.set_muted(str(getattr(data, "payload", "")).strip() != "off")
            return "ok"

        async def on_background(data: Any) -> str:
            self.set_background(str(getattr(data, "payload", "")).strip() == "on")
            return "ok"

        self.room.register_text_stream_handler(SAY_TOPIC, on_say)
        self.room.local_participant.register_rpc_method(STOP_METHOD, on_stop)
        self.room.local_participant.register_rpc_method(MUTE_METHOD, on_mute)
        self.room.local_participant.register_rpc_method(THINKING_METHOD, on_thinking)
        self.room.local_participant.register_rpc_method(
            BACKGROUND_METHOD, on_background
        )


class ListeningAgent(Agent):
    """No instructions and no model: it only reports what the user said."""

    def __init__(self, bridge_ref: list[VoiceBridge]) -> None:
        super().__init__(instructions="")
        self._bridge_ref = bridge_ref

    async def on_user_turn_completed(self, turn_ctx: Any, new_message: Any) -> None:
        if self._bridge_ref:
            await self._bridge_ref[0].publish_turn(new_message.text_content or "")


def speech_pipeline(metadata: dict[str, Any]):
    """The worker's default speech pipeline, with the voice and language the
    app asked for."""

    from voice_worker.builders.pipeline.components.vad import build_vad
    from voice_worker.builders.pipeline.providers import build_stt, build_tts
    from voice_worker.builders.pipeline.resolve import default_resolved_pipeline
    from voice_worker.config.capabilities import resolve_capabilities

    language = metadata.get("language") or None
    resolved = default_resolved_pipeline(language=language)
    voice = metadata.get("voice")
    tts_spec = dataclasses.replace(resolved.tts, voice=voice) if voice else resolved.tts
    vad = build_vad()
    capabilities = resolve_capabilities(get_settings())

    return {
        "stt": build_stt(resolved.stt, vad_instance=vad),
        "tts": build_tts(tts_spec),
        "vad": vad,
        "turn_handling": TurnHandlingOptions(
            turn_detection=inference.TurnDetector(
                version=capabilities.turn_detector_version
            ),
            interruption={"mode": capabilities.interruption_mode},
        ),
    }


async def run_assistant_job(
    ctx: Any,
    metadata: dict[str, Any],
    *,
    pipeline: dict[str, Any] | None = None,
    idle_seconds: float = IDLE_SECONDS,
    background_idle_seconds: float = BACKGROUND_IDLE_SECONDS,
    max_seconds: float = HARD_CAP_SECONDS,
) -> None:
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)
    bridge_ref: list[VoiceBridge] = []
    # No model here: Ask Kora answers in the API, and this session only speaks.
    session = AgentSession(
        llm=None,  # pyright: ignore[reportArgumentType]
        **(pipeline or speech_pipeline(metadata)),
    )
    sounds = BackgroundAudioPlayer()
    bridge = VoiceBridge(ctx.room, session, sounds)
    bridge_ref.append(bridge)
    bridge.register()
    done = asyncio.Event()
    ctx.room.on("participant_disconnected", lambda *_: done.set())
    ctx.room.on("disconnected", lambda *_: done.set())
    await session.start(agent=ListeningAgent(bridge_ref), room=ctx.room)
    await sounds.start(room=ctx.room, agent_session=session)
    logger.info("Ask Kora voice session in %s", ctx.room.name)

    try:
        await asyncio.wait_for(
            _until_done(done, bridge, idle_seconds, background_idle_seconds),
            timeout=max_seconds,
        )
    except TimeoutError:
        logger.info("Ask Kora voice session reached its limit in %s", ctx.room.name)
    finally:
        await sounds.aclose()
        await session.aclose()
        ctx.shutdown("voice session ended")


async def _until_done(
    done: asyncio.Event,
    bridge: VoiceBridge,
    idle_seconds: float,
    background_idle_seconds: float | None = None,
) -> None:
    """Return when the user leaves, or after ``idle_seconds`` of nothing
    (``background_idle_seconds`` while the app is in the background)."""

    background = (
        idle_seconds if background_idle_seconds is None else background_idle_seconds
    )
    while not done.is_set():
        limit = bridge.idle_limit(idle_seconds, background)
        await asyncio.sleep(min(1.0, limit))

        if time.monotonic() - bridge.last_activity > bridge.idle_limit(
            idle_seconds, background
        ):
            return


async def run_dictation_job(
    ctx: Any,
    metadata: dict[str, Any],
    *,
    engine: Any = None,
    max_seconds: float = DICTATION_CAP_SECONDS,
) -> None:
    """Transcribe the one user in the room; leave when they do."""

    from voice_worker.jobs.people.transcribe import default_engine

    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)
    engine = engine or default_engine()
    done = asyncio.Event()
    tasks: list[asyncio.Task] = []

    def on_track(track: Any, publication: Any, participant: Any) -> None:
        if track.kind == rtc.TrackKind.KIND_AUDIO and should_transcribe(participant):
            tasks.append(
                asyncio.create_task(
                    transcribe_track(ctx.room, engine, track, participant)
                )
            )

    ctx.room.on("track_subscribed", on_track)
    ctx.room.on("participant_disconnected", lambda *_: done.set())
    ctx.room.on("disconnected", lambda *_: done.set())

    try:
        await asyncio.wait_for(done.wait(), timeout=max_seconds)
    except TimeoutError:
        logger.info("Dictation reached its limit in %s", ctx.room.name)
    finally:
        for task in tasks:
            task.cancel()
        ctx.shutdown("dictation ended")


async def run_assistant_mode(ctx: Any, metadata: dict[str, Any]) -> None:
    if metadata.get("mode") == DICTATION_MODE:
        await run_dictation_job(ctx, metadata)
    else:
        await run_assistant_job(ctx, metadata)
