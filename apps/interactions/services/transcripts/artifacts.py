"""Call recording / transcript persistence and MinIO playback URLs.

Object-store calls (boto3, blocking) run on worker threads and never inside a
database transaction; the row changes that follow them are short
``atomic_core`` units.
"""

import json
import logging
from datetime import timedelta
from typing import Any
from uuid import UUID

from asgiref.sync import sync_to_async
from django.conf import settings
from django.utils import timezone

from apps.common.db import atomic_core, release_db_connection
from apps.interactions.models import CallRecording, CallTranscript, Interaction

logger = logging.getLogger(__name__)

DEFAULT_RETENTION_DAYS = 90


def _retention_due_at():
    days = settings.RECORDINGS_RETENTION_DAYS or DEFAULT_RETENTION_DAYS
    return timezone.now() + timedelta(days=max(days, 1))


def recording_object_key(interaction_id: UUID | str) -> str:
    return f"recordings/{interaction_id}.ogg"


def transcript_storage_key(interaction_id: UUID | str) -> str:
    return f"transcripts/{interaction_id}.json"


def _bucket() -> str:
    return getattr(settings, "RECORDINGS_BUCKET", "recordings")


def s3_region() -> str:
    return settings.AWS_S3_REGION_NAME or "us-east-1"


def s3_path_style() -> bool:
    return settings.AWS_S3_ADDRESSING_STYLE != "virtual"


def _s3_client(*, public: bool = False):
    try:
        import boto3
        from botocore.client import Config
    except ImportError:
        return None

    endpoint = settings.AWS_S3_ENDPOINT_URL

    if public:
        endpoint = settings.AWS_S3_PUBLIC_ENDPOINT_URL or endpoint

    key = settings.AWS_ACCESS_KEY_ID
    secret = settings.AWS_SECRET_ACCESS_KEY
    if not endpoint or not key or not secret:
        return None

    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=key,
        aws_secret_access_key=secret,
        region_name=s3_region(),
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path" if s3_path_style() else "virtual"},
        ),
    )


def _object_exists(object_key: str) -> bool:
    client = _s3_client()
    if client is None:
        # Without storage credentials nothing can be played back, so never mark
        # a recording available on the egress report alone.
        return False

    try:
        client.head_object(Bucket=_bucket(), Key=object_key)
        return True
    except Exception:
        return False


def _put_transcript_json(*, interaction_id: UUID | str, payload: dict) -> str:
    key = transcript_storage_key(interaction_id)
    client = _s3_client()
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    if client is not None:
        try:
            client.put_object(
                Bucket=_bucket(),
                Key=key,
                Body=body,
                ContentType="application/json",
            )
        except Exception:
            logger.exception("Failed to upload transcript %s", key)

    return key


def _read_transcript_text(storage_key: str) -> str:
    """A stored transcript as text, or empty if it cannot be read.

    Older files hold ``lines`` or plain text instead of ``text``.
    """

    client = _s3_client()
    if client is None:
        return ""

    try:
        obj = client.get_object(Bucket=_bucket(), Key=storage_key)
        raw = obj["Body"].read()
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict):
            text = data.get("text") or ""
            if text:
                return str(text)

            lines = data.get("lines") or []
            if isinstance(lines, list):
                return "\n".join(str(line) for line in lines)

        return raw.decode("utf-8")
    except Exception:
        logger.exception("Failed to read transcript %s", storage_key)
        return ""


def _read_transcript_payload(storage_key: str) -> dict:
    client = _s3_client()
    if client is None:
        return {}

    try:
        obj = client.get_object(Bucket=_bucket(), Key=storage_key)
        data = json.loads(obj["Body"].read().decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        logger.exception("Failed to read transcript %s", storage_key)
        return {}


async def get_transcript_payload(*, transcript: CallTranscript) -> dict:
    """The stored JSON (text, lines, history with per-turn timestamps)."""

    if not transcript.storage_key:
        return {}

    await release_db_connection()
    return await sync_to_async(_read_transcript_payload, thread_sensitive=False)(
        transcript.storage_key
    )


def _presign(object_key: str, expires_in: int) -> str | None:
    # Sign against the browser-reachable endpoint (localhost), not the Docker DNS name.
    client = _s3_client(public=True)
    if client is None:
        return None

    try:
        return client.generate_presigned_url(
            "get_object",
            Params={"Bucket": _bucket(), "Key": object_key},
            ExpiresIn=expires_in,
        )
    except Exception:
        logger.exception("Failed to presign recording %s", object_key)
        return None


async def object_exists(object_key: str) -> bool:
    await release_db_connection()
    return await sync_to_async(_object_exists, thread_sensitive=False)(object_key)


async def put_transcript_json(*, interaction_id: UUID | str, payload: dict) -> str:
    """Store transcript JSON in MinIO; return storage key. Falls back to key-only."""

    await release_db_connection()
    return await sync_to_async(_put_transcript_json, thread_sensitive=False)(
        interaction_id=interaction_id, payload=payload
    )


async def get_transcript_text(*, transcript: CallTranscript) -> str:
    if not transcript.storage_key:
        return ""

    await release_db_connection()
    return await sync_to_async(_read_transcript_text, thread_sensitive=False)(
        transcript.storage_key
    )


async def presign_recording_url(
    *, recording: CallRecording, expires_in: int = 900
) -> str | None:
    if recording.status != CallRecording.Status.AVAILABLE or not recording.object_key:
        return None
    return await sync_to_async(_presign, thread_sensitive=False)(
        recording.object_key, expires_in
    )


@atomic_core
def ensure_pending_recording(*, interaction: Interaction) -> CallRecording:
    """Create or reuse a pending CallRecording for egress."""

    existing = (
        CallRecording.objects.select_for_update()
        .filter(interaction=interaction)
        .exclude(status=CallRecording.Status.PURGED)
        .order_by("-created_at")
        .first()
    )

    object_key = recording_object_key(interaction.id)

    if existing is not None:
        if not existing.object_key:
            existing.object_key = object_key
            existing.save(update_fields=["object_key", "updated_at"])
        return existing

    return CallRecording.objects.create(
        organisation_id=interaction.organisation_id,
        interaction=interaction,
        object_key=object_key,
        status=CallRecording.Status.PENDING,
        started_at=timezone.now(),
        retention_due_at=_retention_due_at(),
    )


@atomic_core
def _promote_recording(
    *, recording_id, object_key: str, duration_seconds: int | None
) -> CallRecording:
    recording = CallRecording.objects.select_for_update().get(pk=recording_id)
    if recording.status == CallRecording.Status.AVAILABLE:
        return recording

    recording.object_key = object_key
    recording.status = CallRecording.Status.AVAILABLE
    fields = ["object_key", "status", "updated_at"]

    if duration_seconds is not None:
        recording.duration_seconds = duration_seconds
        fields.append("duration_seconds")

    if recording.retention_due_at is None:
        recording.retention_due_at = _retention_due_at()
        fields.append("retention_due_at")

    recording.save(update_fields=fields)
    return recording


async def mark_recording_available(
    *,
    interaction: Interaction,
    duration_seconds: int | None = None,
    verify_object: bool = True,
) -> CallRecording | None:
    """Flip a pending recording to available once the MinIO object exists."""

    recording = await (
        CallRecording.objects.filter(interaction=interaction)
        .exclude(status=CallRecording.Status.PURGED)
        .order_by("-created_at")
        .afirst()
    )
    if recording is None:
        return None
    if recording.status == CallRecording.Status.AVAILABLE:
        return recording

    object_key = recording.object_key or recording_object_key(interaction.id)
    if verify_object and not await object_exists(object_key):
        return recording

    return await _promote_recording(
        recording_id=recording.id,
        object_key=object_key,
        duration_seconds=duration_seconds,
    )


def history_from_session_report(report: dict | None) -> list[dict[str, Any]]:
    """The messages in a LiveKit session report, from any of the places they may be."""

    if not isinstance(report, dict):
        return []

    for key in ("history", "chat_history", "items", "messages"):
        value = report.get(key)
        # LiveKit Agents nests the turns: {"chat_history": {"items": [...]}}.
        if isinstance(value, dict):
            value = value.get("items")
        if isinstance(value, list) and value:
            return value

    # Nested shapes used by some SDK versions
    chat = report.get("chat_ctx") or report.get("chat_context")
    if isinstance(chat, dict):
        items = chat.get("items") or chat.get("messages")
        if isinstance(items, list):
            return items

    return []


def _spoken_text(item: dict[str, Any]) -> str:
    """The words of a report item, whether stored as text or as parts."""

    content = item.get("content") or item.get("text") or item.get("message")
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                parts.append(str(part.get("text") or part.get("content") or ""))

        content = " ".join(p for p in parts if p)

    return str(content or "")


def lines_from_history(history: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for item in history:
        if not isinstance(item, dict):
            continue

        role = item.get("role") or item.get("type") or item.get("speaker") or "unknown"
        content = _spoken_text(item)
        if not content:
            continue

        lines.append(f"{role}: {content}")

    return lines


# "agent" is a person from the workspace; "assistant" is the AI agent.
TRANSCRIPT_ROLES = ("assistant", "agent", "user")


def turns_from_payload(payload: dict, *, origin: float | None) -> list[dict]:
    """Spoken turns from a stored transcript, with seconds since ``origin``.

    ``origin`` is a Unix time (the recording's or the call's start). Turns come
    from the report history when it was stored, else from the text lines,
    which have no timings.
    """

    turns = []
    for item in payload.get("history") or []:
        if not isinstance(item, dict) or item.get("type", "message") != "message":
            continue

        role = item.get("role")
        text = _spoken_text(item)
        if role not in TRANSCRIPT_ROLES or not text:
            continue

        metrics = item.get("metrics")
        if not isinstance(metrics, dict):
            metrics = {}

        spoken_at = metrics.get("started_speaking_at") or item.get("created_at")
        at_seconds = None

        if origin is not None and isinstance(spoken_at, int | float):
            at_seconds = round(max(spoken_at - origin, 0.0), 1)

        turns.append(
            {
                "role": role,
                "text": text,
                "at_seconds": at_seconds,
                "interrupted": bool(item.get("interrupted")),
            }
        )

    if turns:
        return turns

    for line in payload.get("lines") or []:
        role, sep, text = str(line).partition(": ")
        if sep and role in TRANSCRIPT_ROLES and text:
            turns.append(
                {"role": role, "text": text, "at_seconds": None, "interrupted": False}
            )

    return turns


async def lines_from_interaction_events(*, interaction: Interaction) -> list[str]:
    """Sparse fallback when SessionReport history is empty (e.g. inference outage)."""

    from apps.interactions.models import InteractionEvent

    lines: list[str] = []
    events = InteractionEvent.objects.filter(interaction=interaction).order_by(
        "occurred_at", "received_at"
    )[:80]
    async for event in events:
        payload = event.payload if isinstance(event.payload, dict) else {}
        detail = (
            payload.get("text")
            or payload.get("message")
            or payload.get("reason")
            or payload.get("summary")
            or ""
        )
        if detail:
            lines.append(f"{event.event_type}: {detail}")
        else:
            lines.append(str(event.event_type))

    return lines


@atomic_core
def _save_transcript(
    *, interaction: Interaction, storage_key: str, word_count: int, has_text: bool
) -> CallTranscript:
    status = (
        CallTranscript.Status.AVAILABLE if has_text else CallTranscript.Status.PENDING
    )

    existing = (
        CallTranscript.objects.select_for_update()
        .filter(interaction=interaction, format=CallTranscript.Format.JSON)
        .exclude(status=CallTranscript.Status.PURGED)
        .order_by("-created_at")
        .first()
    )
    if existing is not None:
        existing.storage_key = storage_key
        existing.word_count = word_count
        existing.status = status
        if existing.retention_due_at is None:
            existing.retention_due_at = _retention_due_at()

        existing.save(
            update_fields=[
                "storage_key",
                "word_count",
                "status",
                "retention_due_at",
                "updated_at",
            ]
        )

        return existing

    return CallTranscript.objects.create(
        organisation_id=interaction.organisation_id,
        interaction=interaction,
        format=CallTranscript.Format.JSON,
        storage_key=storage_key,
        word_count=word_count,
        status=status,
        retention_due_at=_retention_due_at(),
    )


async def persist_transcript_from_report(
    *,
    interaction: Interaction,
    report: dict | None,
    usage: dict | None = None,
) -> CallTranscript:
    """Materialize CallTranscript from a LiveKit SessionReport payload.

    What people said after (or without) the AI agent follows the AI's part.
    """

    from apps.interactions.services.transcripts.human_transcript import human_history

    history = [
        *history_from_session_report(report),
        *await human_history(interaction),
    ]
    lines = lines_from_history(history)
    source = "livekit_session_report"

    if not lines:
        lines = await lines_from_interaction_events(interaction=interaction)
        source = "interaction_events_fallback"

    return await store_transcript(
        interaction=interaction,
        history=history,
        lines=lines,
        usage=usage or (report or {}).get("usage") or {},
        source=source,
    )


async def store_transcript(
    *,
    interaction: Interaction,
    history: list[dict],
    source: str,
    lines: list[str] | None = None,
    usage: dict | None = None,
) -> CallTranscript:
    if lines is None:
        lines = lines_from_history(history)

    text = "\n".join(lines)
    payload = {
        "text": text,
        "lines": lines,
        "history": history,
        "usage": usage or {},
        "source": source,
    }

    storage_key = await put_transcript_json(
        interaction_id=interaction.id, payload=payload
    )

    return await _save_transcript(
        interaction=interaction,
        storage_key=storage_key,
        word_count=len(text.split()) if text else 0,
        has_text=bool(text),
    )


@atomic_core
def merge_usage_into_metadata(*, interaction: Interaction, usage: dict | None) -> None:
    if not usage:
        return

    locked = Interaction.objects.select_for_update().get(pk=interaction.pk)
    meta = dict(locked.metadata or {})
    meta["session_usage"] = usage
    locked.metadata = meta
    locked.save(update_fields=["metadata", "updated_at"])
    interaction.metadata = meta
