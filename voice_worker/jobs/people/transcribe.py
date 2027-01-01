"""Live transcript for supervisors (M09).

The platform dispatches this worker with ``mode: transcribe`` when a supervisor
joins a call that a person is handling (the AI agent publishes its own
transcripts, and it has left by then). It joins without publishing anything,
turns each person's speech into LiveKit's standard ``lk.transcription`` text
streams, and leaves when no supervisor is left or the call ends.

Everyone in the room gets the same stream: the supervisor's intervention screen
and the agent's call screen. Nothing is stored here.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from typing import Any

from livekit import rtc
from livekit.agents import AutoSubscribe, stt

logger = logging.getLogger(__name__)

TRANSCRIBE_MODE = "transcribe"
TOPIC = "lk.transcription"
SUPERVISOR_PREFIX = "supervisor-"
TRANSCRIBE_MAX_SECONDS = 4 * 60 * 60


def is_transcribe_job(metadata: dict[str, Any]) -> bool:
    return metadata.get("mode") == TRANSCRIBE_MODE


def is_supervisor(participant: Any) -> bool:
    return str(getattr(participant, "identity", "")).startswith(SUPERVISOR_PREFIX)


def should_transcribe(participant: Any) -> bool:
    """The customer and the desk agent. Not supervisors, not other agents/bots."""

    if is_supervisor(participant):
        return False
    return (
        getattr(participant, "kind", None) != rtc.ParticipantKind.PARTICIPANT_KIND_AGENT
    )


def transcript_attributes(*, track_sid: str, segment_id: str, final: bool) -> dict:
    return {
        "lk.transcribed_track_id": track_sid,
        "lk.segment_id": segment_id,
        "lk.transcription_final": "true" if final else "false",
    }


def default_engine() -> stt.STT:
    """The worker's default speech-to-text, streaming through a VAD if it can't."""

    from voice_worker.builders.pipeline.components.vad import build_vad
    from voice_worker.builders.pipeline.providers import build_stt
    from voice_worker.builders.pipeline.resolve import default_resolved_pipeline

    vad = build_vad()
    engine = build_stt(default_resolved_pipeline().stt, vad_instance=vad)
    if not engine.capabilities.streaming:
        engine = stt.StreamAdapter(stt=engine, vad=vad)

    return engine


async def run_transcribe_job(
    ctx: Any,
    *,
    engine: stt.STT | None = None,
    max_seconds: float = TRANSCRIBE_MAX_SECONDS,
) -> None:
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)
    engine = engine or default_engine()
    done = asyncio.Event()
    speakers: dict[str, asyncio.Task] = {}

    def on_track(track: Any, publication: Any, participant: Any) -> None:
        if track.kind != rtc.TrackKind.KIND_AUDIO or not should_transcribe(participant):
            return
        speakers[publication.sid] = asyncio.create_task(
            transcribe_track(ctx.room, engine, track, participant)
        )

    def on_left(participant: Any) -> None:
        still_watching = any(
            is_supervisor(other) for other in ctx.room.remote_participants.values()
        )
        if not still_watching:
            done.set()

    ctx.room.on("track_subscribed", on_track)
    ctx.room.on("participant_disconnected", on_left)
    ctx.room.on("disconnected", lambda *_: done.set())
    logger.info("Transcribing %s for a supervisor", ctx.room.name)

    try:
        await asyncio.wait_for(done.wait(), timeout=max_seconds)
    except TimeoutError:
        logger.info("Transcript reached its limit in %s; leaving", ctx.room.name)
    finally:
        for task in speakers.values():
            task.cancel()
        ctx.shutdown("transcript ended")


async def transcribe_track(
    room: Any,
    engine: stt.STT,
    track: Any,
    speaker: Any,
    *,
    on_final: Callable[[str, float], None] | None = None,
) -> None:
    """One speaker: audio in, interim and final text segments out.

    ``on_final`` gets each finished sentence and when it began (Unix time),
    before anyone else sees it.
    """

    audio = rtc.AudioStream(track)
    recogniser = engine.stream()

    async def feed() -> None:
        async for event in audio:
            recogniser.push_frame(event.frame)
        # The microphone is gone: let the recogniser finish its last sentence.
        recogniser.end_input()

    feeder = asyncio.create_task(feed())
    segment_id = uuid.uuid4().hex
    began_at: float | None = None

    try:
        async for event in recogniser:
            if event.type not in (
                stt.SpeechEventType.INTERIM_TRANSCRIPT,
                stt.SpeechEventType.FINAL_TRANSCRIPT,
            ):
                continue

            text = event.alternatives[0].text.strip() if event.alternatives else ""
            if not text:
                continue

            final = event.type == stt.SpeechEventType.FINAL_TRANSCRIPT
            began_at = began_at or time.time()

            if final and on_final is not None:
                on_final(text, began_at)

            try:
                await publish_segment(
                    room,
                    speaker,
                    track_sid=track.sid,
                    segment_id=segment_id,
                    text=text,
                    final=final,
                )
            except Exception:  # noqa: BLE001 - the room may already be closed
                logger.debug("Live line not shown in %s", room.name)

            if final:
                segment_id = uuid.uuid4().hex
                began_at = None
    except asyncio.CancelledError:
        pass
    except Exception:  # noqa: BLE001 - one speaker failing never ends the job
        logger.exception("Transcription stopped for a speaker in %s", room.name)
    finally:
        feeder.cancel()
        await recogniser.aclose()
        await audio.aclose()


async def publish_segment(
    room: Any, speaker: Any, *, track_sid: str, segment_id: str, text: str, final: bool
) -> None:
    """Sent as the speaker, so clients label it like an agent's own transcript."""

    writer = await room.local_participant.stream_text(
        topic=TOPIC,
        attributes=transcript_attributes(
            track_sid=track_sid, segment_id=segment_id, final=final
        ),
        sender_identity=speaker.identity,
    )

    await writer.write(text)
    await writer.aclose()
