"""Hold music for a desk agent's call (M07, MOB-BE-45).

The platform dispatches this worker into the call room with ``mode: hold``
when the agent presses Hold, and removes it on Resume. It publishes only the
built-in hold music: no speech, no tools, no session records. It also leaves
by itself if the customer hangs up or after ``HOLD_MAX_SECONDS``.
"""

import asyncio
import logging
from typing import Any

from livekit import rtc
from livekit.agents import AudioConfig, BackgroundAudioPlayer, BuiltinAudioClip

logger = logging.getLogger(__name__)

HOLD_MODE = "hold"
HOLD_MAX_SECONDS = 30 * 60


def is_hold_job(metadata: dict[str, Any]) -> bool:
    return metadata.get("mode") == HOLD_MODE


def _is_customer(participant: Any) -> bool:
    return (
        getattr(participant, "kind", None) == rtc.ParticipantKind.PARTICIPANT_KIND_SIP
    )


async def run_hold_job(ctx: Any, *, max_seconds: float = HOLD_MAX_SECONDS) -> None:
    await ctx.connect()
    done = asyncio.Event()

    def _left(participant: Any) -> None:
        if _is_customer(participant):
            done.set()

    ctx.room.on("participant_disconnected", _left)
    ctx.room.on("disconnected", lambda *_: done.set())

    player = BackgroundAudioPlayer(
        ambient_sound=AudioConfig(BuiltinAudioClip.HOLD_MUSIC, volume=0.8)
    )
    await player.start(room=ctx.room)
    logger.info("Hold music playing in %s", ctx.room.name)

    try:
        await asyncio.wait_for(done.wait(), timeout=max_seconds)
    except TimeoutError:
        logger.info("Hold reached its limit in %s; leaving", ctx.room.name)
    finally:
        await player.aclose()
        ctx.shutdown("hold ended")
