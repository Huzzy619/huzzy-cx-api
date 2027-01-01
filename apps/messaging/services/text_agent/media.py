"""Voice notes, photos and files a customer sends to the AI agent."""

import base64
import logging

from apps.ai_core.transcription import TranscriptionFailed, transcribe
from apps.messaging.models import Message, MessageAsset
from apps.messaging.services.attachments.desk_uploads import read_object
from apps.messaging.services.attachments.file_types import real_type

logger = logging.getLogger(__name__)

MAX_PHOTO_BYTES = 5 * 1024 * 1024
_PHOTOS = {"image/jpeg", "image/png", "image/webp"}
_MAX_PHOTOS = 4
PHOTOS_AGAIN = 2
PHOTO = "[Photo]"
SEEN_BEFORE = (
    "[Photo you looked at earlier and can't open again. Trust what you said about it.]"
)
UNREADABLE_PHOTO = "[The photo could not be opened. Ask them to describe it.]"


def _type(asset: MessageAsset) -> str:
    return (asset.mime_type or "").split(";")[0].strip().lower()


def _is_audio(asset: MessageAsset) -> bool:
    return _type(asset).startswith("audio/")


def words_for(mime_type: str, heard: str = "") -> str:
    """A file in words. ``heard`` is what was said in a voice note."""

    if mime_type.startswith("audio/"):
        if heard:
            return f"[Voice note] {heard}"
        return "[Voice note that could not be understood. Ask them to type it.]"

    if mime_type in _PHOTOS:
        return PHOTO

    return "[File you cannot open. Ask them to describe it or send a photo.]"


def describe(message: Message) -> str:
    """The message in words, for the model and for reports."""

    parts = [message.body.strip()] if message.body.strip() else []
    heard = (message.raw or {}).get("transcript") or {}
    parts += [
        words_for(_type(asset), heard.get("text") or "") for asset in _assets(message)
    ]
    if not parts:
        parts.append("[Message you cannot read. Ask them to type it.]")

    return "\n".join(parts)


def _assets(message: Message) -> list[MessageAsset]:
    return list(message.assets.all())  # type: ignore[attr-defined]


async def understand(messages: list[Message]) -> float:
    """Turn voice notes into text, saved on the message so the desk shows it too.

    Returns the seconds of audio transcribed now.
    """

    seconds = 0.0
    for message in messages:
        if "transcript" in (message.raw or {}):
            continue
        for asset in _assets(message):
            if _is_audio(asset):
                seconds += await _transcribe(message, asset)
                break

    return seconds


async def _transcribe(message: Message, asset: MessageAsset) -> float:
    try:
        content = await read_object(asset.object_key)
        heard = await transcribe(content=content, mime_type=_type(asset))
    except TranscriptionFailed as exc:
        logger.info("voice note not transcribed message=%s: %s", message.pk, exc)
        result, seconds = {"failed": True}, 0.0
    except Exception:  # noqa: BLE001 - the agent asks them to type it instead
        logger.exception("voice note failed message=%s", message.pk)
        result, seconds = {"failed": True}, 0.0
    else:
        result = {"text": heard.text, "seconds": heard.seconds}
        seconds = heard.seconds

    message.raw = {**(message.raw or {}), "transcript": result}
    await message.asave(update_fields=["raw", "updated_at"])

    return seconds


async def as_model_rows(messages: list[Message]) -> list[dict]:
    """The unanswered messages, with their photos for the model to look at."""

    rows = []
    photos = 0
    for message in messages:
        parts: list[dict] = [{"type": "text", "text": describe(message)}]
        for asset in _assets(message):
            if _type(asset) not in _PHOTOS or photos >= _MAX_PHOTOS:
                continue

            photo = await _photo(asset)
            if photo is None:
                parts.append({"type": "text", "text": UNREADABLE_PHOTO})
                continue

            photos += 1
            parts.append(photo)

        content = parts if len(parts) > 1 else parts[0]["text"]
        rows.append({"role": "user", "content": content, "at": message.created_at})

    return rows


def show_again(rows: list[tuple[dict, list[dict]]]) -> None:
    """Put photos back in earlier rows, so the agent can be asked about them.

    ``rows`` are the customer's messages, oldest first, each with its photos.
    Every photo is paid for again on each reply, so only the newest are shown.
    """

    left = PHOTOS_AGAIN
    for row, photos in reversed(rows):
        shown = photos[-left:] if left else []
        left -= len(shown)
        words = row["content"]
        if len(shown) < words.count(PHOTO):
            words = words.replace(PHOTO, SEEN_BEFORE, words.count(PHOTO) - len(shown))

        row["content"] = [{"type": "text", "text": words}, *shown] if shown else words


async def photos_in(message: Message) -> list[dict]:
    photos = [
        await _photo(asset) for asset in _assets(message) if _type(asset) in _PHOTOS
    ]
    return [photo for photo in photos if photo is not None]


async def _photo(asset: MessageAsset) -> dict | None:
    if not 0 < asset.size_bytes <= MAX_PHOTO_BYTES:
        return None

    try:
        content = await read_object(asset.object_key)
    except Exception:  # noqa: BLE001 - the agent asks them to describe it instead
        logger.exception("photo not readable asset=%s", asset.pk)
        return None

    return photo_part(content)


def photo_part(content: bytes) -> dict | None:
    """A photo for the model to look at.

    Its type comes from its first bytes: a wrong label fails the whole reply.
    """

    mime_type = real_type(content, "")
    if mime_type not in _PHOTOS or len(content) > MAX_PHOTO_BYTES:
        return None

    encoded = base64.b64encode(content).decode()
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{mime_type};base64,{encoded}"},
    }
