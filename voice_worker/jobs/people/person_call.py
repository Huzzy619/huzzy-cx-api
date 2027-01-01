"""A call between people: direct calls, and calls the assistant handed over.

The platform dispatches this worker with ``mode: person_call``. It never speaks.
It writes down what both sides say and sends that to the platform once, when the
call is over. For a direct call it also dials, reports what happened, and ends the
call when only one side is left, so nobody waits on a dead line.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from livekit import api, rtc
from livekit.agents import AutoSubscribe, stt

from voice_worker.call.outbound import (
    CALLEE_IDENTITY,
    classify_dial_failure,
)
from voice_worker.call.takeover import DESK_AGENT_PREFIX
from voice_worker.clients.kora_client import KoraClient
from voice_worker.config.settings import get_settings
from voice_worker.jobs.people.transcribe import (
    default_engine,
    should_transcribe,
    transcribe_track,
)

logger = logging.getLogger(__name__)

PERSON_CALL_MODE = "person_call"
# The platform keeps this participant when it removes the assistant.
SCRIBE_PREFIX = "scribe-"
REPORT_EVENT = "voice_session.human_report"

MAX_SECONDS = 4 * 60 * 60
# How long the caller's browser gets to join before anyone is rung.
CALLER_JOIN_SECONDS = 30.0
RING_SECONDS = 60.0
# A caller who reloads the page rejoins within this; then the phone is hung up.
CALLER_RETURN_SECONDS = 20.0
# For the recogniser to finish the last sentence.
FLUSH_SECONDS = 4.0


def is_person_call(metadata: dict[str, Any]) -> bool:
    return metadata.get("mode") == PERSON_CALL_MODE


@dataclass
class Transcript:
    """Finished sentences, in the shape of the assistant's own report."""

    turns: list[dict[str, Any]] = field(default_factory=list)

    def add(self, speaker: Any, text: str, began_at: float) -> None:
        person = str(speaker.identity).startswith(DESK_AGENT_PREFIX)
        self.turns.append(
            {
                "type": "message",
                "role": "agent" if person else "user",
                "content": [text],
                "created_at": began_at,
            }
        )


class Scribe:
    """Transcribes everyone on the call, one recogniser per microphone."""

    def __init__(self, room: Any, engine: stt.STT) -> None:
        self.transcript = Transcript()
        self._room = room
        self._engine = engine
        self._speakers: dict[str, asyncio.Task] = {}
        room.on("track_subscribed", self._on_track)

    def _on_track(self, track: Any, publication: Any, participant: Any) -> None:
        if track.kind != rtc.TrackKind.KIND_AUDIO or not should_transcribe(participant):
            return
        self._speakers[publication.sid] = asyncio.create_task(
            transcribe_track(
                self._room,
                self._engine,
                track,
                participant,
                on_final=lambda text, began_at: self.transcript.add(
                    participant, text, began_at
                ),
            )
        )

    async def finish(self) -> None:
        """Give the last words a moment to arrive, then stop."""

        tasks = list(self._speakers.values())
        if not tasks:
            return

        _done, unfinished = await asyncio.wait(tasks, timeout=FLUSH_SECONDS)
        for task in unfinished:
            task.cancel()

        await asyncio.gather(*tasks, return_exceptions=True)


class RoomWatch:
    """Who is still on the call."""

    def __init__(self, room: Any) -> None:
        self._room = room
        self._changed = asyncio.Event()
        self.closed = False
        for event in ("participant_connected", "participant_disconnected"):
            room.on(event, lambda *_: self._changed.set())

        room.on("disconnected", self._on_closed)

    def _on_closed(self, *_: Any) -> None:
        self.closed = True
        self._changed.set()

    def has(self, identity: str) -> bool:
        return not self.closed and identity in self._room.remote_participants

    async def until(self, condition: Any, timeout: float) -> bool:
        """False when the time ran out first."""

        deadline = time.monotonic() + timeout

        while not condition():
            left = deadline - time.monotonic()
            if left <= 0:
                return False

            self._changed.clear()

            try:
                await asyncio.wait_for(self._changed.wait(), timeout=left)
            except TimeoutError:
                return bool(condition())

        return True


async def run_person_call(
    ctx: Any,
    metadata: dict[str, Any],
    *,
    client: Any = None,
    engine: stt.STT | None = None,
) -> None:
    client = client or KoraClient(get_settings())
    session_id = str(metadata["voice_session_id"])
    dial = metadata.get("dial")

    # Fetched first: once the call is over, the platform no longer issues it.
    try:
        await client.use_session(
            voice_session_id=session_id,
            organisation_id=str(metadata["organisation_id"]),
            room_name=str(metadata["room_name"]),
        )
    except Exception:
        if dial:
            # Closing the room is what tells the platform the call failed.
            await _close_room(ctx)
        raise

    watch = RoomWatch(ctx.room)
    scribe = Scribe(ctx.room, engine or default_engine())
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)

    try:
        if dial:
            await _direct_call(ctx, client, session_id, dial, watch)
        else:
            await watch.until(lambda: watch.closed, MAX_SECONDS)
    finally:
        await scribe.finish()
        await _send_transcript(client, session_id, scribe.transcript)
        await client.aclose()
        ctx.shutdown("the call is over")


async def _direct_call(
    ctx: Any, client: Any, session_id: str, dial: dict[str, str], watch: RoomWatch
) -> None:
    async def report(outcome: str) -> None:
        try:
            await client.report_call_outcome(
                voice_session_id=session_id, outcome=outcome
            )
        except Exception:
            logger.exception("Could not report the call as %s", outcome)

    caller = dial["caller_identity"]

    try:
        outcome = await _ring(ctx, dial, watch)
        await report(outcome)

        if outcome == "answered":
            await _until_one_side_left(watch, caller)
            await report("ended")
    finally:
        # Also hangs up the phone, whichever side left first.
        await _close_room(ctx)


async def _ring(ctx: Any, dial: dict[str, str], watch: RoomWatch) -> str:
    """``answered``, or why nobody is on the line."""

    caller = dial["caller_identity"]
    joined = await watch.until(
        lambda: watch.closed or watch.has(caller), CALLER_JOIN_SECONDS
    )
    if not joined or not watch.has(caller):
        logger.info("The caller never joined; nobody was rung")
        return "cancelled"

    ringing = asyncio.create_task(_dial(ctx, dial))
    # Reloading the page is not hanging up, so an absence has to last.
    gone = asyncio.create_task(_until_gone(watch, caller))
    done, _ = await asyncio.wait({ringing, gone}, return_when=asyncio.FIRST_COMPLETED)
    gone.cancel()

    if ringing in done:
        return ringing.result()

    ringing.cancel()
    return "cancelled"


async def _dial(ctx: Any, dial: dict[str, str]) -> str:
    try:
        await ctx.api.sip.create_sip_participant(
            api.CreateSIPParticipantRequest(
                room_name=ctx.room.name,
                sip_trunk_id=dial["trunk_id"],
                sip_call_to=dial["phone_number"],
                sip_number=dial.get("from_number") or "",
                participant_identity=CALLEE_IDENTITY,
                wait_until_answered=True,
                # The person calling hears it ring.
                play_dialtone=True,
            ),
            timeout=RING_SECONDS,
        )
    except api.SipCallError as exc:
        code = int(exc.sip_status_code or 0)
        logger.info("Direct call not answered (SIP %s)", code)
        return classify_dial_failure(code)
    except Exception:
        logger.exception("Could not place the direct call")
        return "failed"

    return "answered"


async def _until_gone(watch: RoomWatch, identity: str) -> None:
    """Returns once this person has been away too long to be reloading."""

    while not watch.closed:
        await watch.until(lambda: watch.closed or not watch.has(identity), MAX_SECONDS)
        came_back = await watch.until(
            lambda: watch.closed or watch.has(identity), CALLER_RETURN_SECONDS
        )
        if not came_back:
            return


async def _until_one_side_left(watch: RoomWatch, caller: str) -> None:
    caller_gone = asyncio.create_task(_until_gone(watch, caller))
    phone_gone = asyncio.create_task(
        watch.until(lambda: not watch.has(CALLEE_IDENTITY), MAX_SECONDS)
    )
    _, waiting = await asyncio.wait(
        {caller_gone, phone_gone}, return_when=asyncio.FIRST_COMPLETED
    )
    for task in waiting:
        task.cancel()


async def _close_room(ctx: Any) -> None:
    try:
        await ctx.delete_room()
    except Exception:
        logger.warning("Could not close %s; it may be gone already", ctx.room.name)


async def _send_transcript(client: Any, session_id: str, transcript: Transcript):
    """Sent even when empty: post-call work waits for it."""

    try:
        await client.record_event(
            voice_session_id=session_id,
            event_type=REPORT_EVENT,
            source_event_id=f"human-report:{session_id}",
            payload={
                "history": sorted(transcript.turns, key=lambda turn: turn["created_at"])
            },
        )
    except Exception:
        logger.exception("Could not send the transcript of %s", session_id)
