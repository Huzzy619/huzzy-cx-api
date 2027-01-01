"""End the call for the other side too.

If the assistant just leaves, a phone caller sits in silence. Deleting the room
disconnects SIP and browser callers. WhatsApp also has a leg at Meta that only
the platform can close.
"""

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

WHATSAPP = "whatsapp"


async def hang_up(
    job: Any, client: Any, *, voice_session_id: str, channel: str | None
) -> None:
    if channel == WHATSAPP and await _platform_hang_up(client, voice_session_id):
        return
    # Everyone else, and the fallback when the platform could not hang up.
    await job.delete_room()


async def _platform_hang_up(client: Any, voice_session_id: str) -> bool:
    """True when nothing is left for the worker to do. Tries twice.

    On failure the platform records it on the session: Meta's leg may need
    closing even after the room is gone.
    """

    for _ in range(2):
        try:
            result = await client.hang_up(voice_session_id=voice_session_id)
        except Exception:
            logger.exception("Platform hang-up failed for %s", voice_session_id)
            continue

        # "handed_off": a person has the call, so it is not ours to end.
        if result.get("hung_up") or result.get("error") == "handed_off":
            return True

        logger.warning(
            "Platform could not hang up %s: %s", voice_session_id, result.get("error")
        )

    return False


async def enforce_max_duration(
    job: Any,
    client: Any,
    *,
    voice_session_id: str,
    channel: str | None,
    seconds: float,
) -> None:
    await asyncio.sleep(seconds)
    logger.info("Max call duration of %ss reached; hanging up", seconds)

    try:
        await hang_up(job, client, voice_session_id=voice_session_id, channel=channel)
    except Exception:
        logger.exception("Could not hang up session %s", voice_session_id)
    finally:
        job.shutdown()
