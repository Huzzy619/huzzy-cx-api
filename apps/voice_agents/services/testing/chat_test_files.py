"""Photos and voice notes in a test chat, read the way a real chat reads them."""

import logging
from dataclasses import dataclass, field

from apps.ai_core.transcription import TranscriptionFailed, transcribe
from apps.common.cache import cache
from apps.common.exceptions import ValidationError

logger = logging.getLogger(__name__)

MAX_FILES = 4
MAX_FILE_MB = 16
_KEEP_PHOTOS_SECONDS = 60 * 60


@dataclass(frozen=True)
class SentFile:
    name: str
    mime_type: str
    content: bytes


@dataclass(frozen=True)
class ReadFiles:
    words: list[str] = field(default_factory=list)
    photos: list[dict] = field(default_factory=list)


def check_files(files: list[SentFile]) -> None:
    if len(files) > MAX_FILES:
        raise ValidationError(f"Send up to {MAX_FILES} files at a time.")
    if any(len(file.content) > MAX_FILE_MB * 1024 * 1024 for file in files):
        raise ValidationError(f"Each file can be up to {MAX_FILE_MB} MB.")


async def read_files(files: list[SentFile]) -> ReadFiles:
    """Voice notes become text. Photos go to the model with this message only."""

    from apps.messaging.services.attachments.file_types import real_type
    from apps.messaging.services.text_agent.media import (
        PHOTO,
        UNREADABLE_PHOTO,
        photo_part,
        words_for,
    )

    read = ReadFiles()
    for file in files:
        mime_type = real_type(file.content, file.mime_type)
        heard = await _hear(file, mime_type) if mime_type.startswith("audio/") else ""
        words = words_for(mime_type, heard)
        if words == PHOTO:
            photo = photo_part(file.content)
            if photo is None:
                words = UNREADABLE_PHOTO
            else:
                read.photos.append(photo)

        read.words.append(words)

    return read


def _photos_key(agent_id, thread_key: str) -> str:
    return f"chat-test:photos:{agent_id}:{thread_key}"


async def keep_photos(agent_id, thread_key: str, position: int, photos: list) -> None:
    """Hold the newest photos for an hour, under their place in the thread."""

    from apps.messaging.services.text_agent.media import PHOTOS_AGAIN

    if not photos:
        return

    key = _photos_key(agent_id, thread_key)
    kept = {**(await cache.aget(key) or {}), position: photos[-PHOTOS_AGAIN:]}
    newest = dict(sorted(kept.items())[-PHOTOS_AGAIN:])
    await cache.aset(key, newest, timeout=_KEEP_PHOTOS_SECONDS)


async def with_photos(agent_id, thread_key: str, stored: list[dict]) -> list[dict]:
    """The thread with its photos back, so the agent can be asked about them."""

    from apps.messaging.services.text_agent.media import show_again

    rows = [dict(row) for row in stored]
    kept = await cache.aget(_photos_key(agent_id, thread_key)) or {}
    show_again(
        [
            (row, kept.get(position, []))
            for position, row in enumerate(rows)
            if row.get("role") == "user"
        ]
    )

    return rows


async def _hear(file: SentFile, mime_type: str) -> str:
    try:
        return (await transcribe(content=file.content, mime_type=mime_type)).text
    except TranscriptionFailed as exc:
        logger.info("test voice note not transcribed: %s", exc)
    except Exception:  # noqa: BLE001 - the agent asks them to type it, as in a real chat
        logger.exception("test voice note failed")

    return ""
