"""Turn a recorded voice note into text.

``TRANSCRIPTION_BASE_URL`` can point at any server with the same
``/audio/transcriptions`` API.
"""

from dataclasses import dataclass

import httpx
from django.conf import settings

from apps.common.db import release_db_connection

MAX_BYTES = 16 * 1024 * 1024
MAX_SECONDS = 5 * 60

_EXTENSIONS = {
    "audio/ogg": "ogg",
    "audio/opus": "ogg",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mp4": "m4a",
    "audio/m4a": "m4a",
    "audio/x-m4a": "m4a",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/webm": "webm",
}


class TranscriptionFailed(RuntimeError):
    """This recording cannot be turned into text."""


@dataclass(frozen=True)
class Transcript:
    text: str
    seconds: float


async def transcribe(*, content: bytes, mime_type: str) -> Transcript:
    """Turn a voice note into text.

    Format, size and length are checked before the paid call.
    ``TranscriptionFailed`` means trying again will not help. HTTP errors other
    than 400 are raised as they are, so the caller can retry.
    """

    extension = _EXTENSIONS.get(mime_type)
    if extension is None:
        raise TranscriptionFailed(f"unsupported format {mime_type}")
    if not 0 < len(content) <= MAX_BYTES:
        raise TranscriptionFailed("empty or too large")
    if _ogg_seconds(content) > MAX_SECONDS:
        raise TranscriptionFailed("too long")

    key = settings.TRANSCRIPTION_API_KEY
    if not key:
        raise TranscriptionFailed("no transcription key is set")

    await release_db_connection()

    async with httpx.AsyncClient(timeout=40) as client:
        response = await client.post(
            f"{settings.TRANSCRIPTION_BASE_URL.rstrip('/')}/audio/transcriptions",
            headers={"Authorization": f"Bearer {key}"},
            data={
                "model": settings.TRANSCRIPTION_MODEL,
                "response_format": "verbose_json",
            },
            files={"file": (f"voice-note.{extension}", content, mime_type)},
        )

    if response.status_code == httpx.codes.BAD_REQUEST:
        raise TranscriptionFailed("the recording was refused")

    response.raise_for_status()
    data = response.json()
    text = str(data.get("text") or "").strip()
    if not text:
        raise TranscriptionFailed("nothing was said")

    return Transcript(text=text, seconds=float(data.get("duration") or 0))


def _ogg_seconds(content: bytes) -> float:
    """Length of an Ogg Opus recording, or 0 when it is another format.

    Its last page says how many samples came before, always at 48 kHz.
    """

    page = content.rfind(b"OggS")
    if page < 0 or b"OpusHead" not in content[:200]:
        return 0.0

    return int.from_bytes(content[page + 6 : page + 14], "little") / 48_000
