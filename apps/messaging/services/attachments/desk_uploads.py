"""Outbound attachments from the desk (MOB-BE-42).

The agent uploads one file; it is checked (type by its first bytes, not the
name or the client's word; size within WhatsApp's limits), stored privately,
and held for an hour as an ``upload_id`` scoped to that interaction. Sending a
message with the ``upload_id`` attaches it. Images and PDFs only in v1.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import asdict, dataclass

from asgiref.sync import sync_to_async

from apps.common.cache import cache
from apps.common.db import release_db_connection
from apps.common.exceptions import NotFoundError, ValidationError

logger = logging.getLogger(__name__)

UPLOAD_TTL_SECONDS = 60 * 60
MB = 1024 * 1024
# WhatsApp Cloud API: images ≤ 5 MB; documents ≤ 100 MB (we cap lower for phones).
LIMITS = {"image/jpeg": 5 * MB, "image/png": 5 * MB, "application/pdf": 16 * MB}
KIND = {"image/jpeg": "image", "image/png": "image", "application/pdf": "document"}


@dataclass(frozen=True)
class PendingUpload:
    upload_id: str
    organisation_id: str
    interaction_id: str
    user_id: str
    object_key: str
    mime_type: str
    kind: str
    size_bytes: int
    filename: str


def sniff(content: bytes) -> str | None:
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"%PDF-"):
        return "application/pdf"

    return None


def _clean_name(name: str, mime: str) -> str:
    base = "".join(c for c in (name or "").split("/")[-1] if c.isalnum() or c in "._- ")
    base = base.strip()[:80]
    if base:
        return base

    return {"image/jpeg": "photo.jpg", "image/png": "image.png"}.get(
        mime, "document.pdf"
    )


def _key(upload_id: str) -> str:
    return f"desk:upload:{upload_id}"


def _s3():
    from apps.interactions.services.transcripts.artifacts import _bucket, _s3_client

    return _s3_client(), _bucket()


def _put(key: str, content: bytes, mime: str) -> None:
    client, bucket = _s3()
    if client is None:
        return

    client.put_object(Bucket=bucket, Key=key, Body=content, ContentType=mime)


def _get(key: str) -> bytes:
    client, bucket = _s3()
    if client is None:
        return b""

    return client.get_object(Bucket=bucket, Key=key)["Body"].read()


async def read_object(key: str) -> bytes:
    await release_db_connection()
    return await sync_to_async(_get, thread_sensitive=False)(key)


async def create_upload(
    *, organisation_id, interaction_id, user_id, content: bytes, filename: str
) -> PendingUpload:
    mime = sniff(content[:16])
    if mime is None:
        raise ValidationError("Send a photo (JPEG or PNG) or a PDF.")

    if not content or len(content) > LIMITS[mime]:
        limit = LIMITS[mime] // MB
        raise ValidationError(f"That file is too large. The limit is {limit} MB.")

    upload_id = uuid.uuid4().hex
    key = f"messaging/{organisation_id}/{interaction_id}/uploads/{upload_id}"
    await release_db_connection()
    await sync_to_async(_put, thread_sensitive=False)(key, content, mime)

    upload = PendingUpload(
        upload_id=upload_id,
        organisation_id=str(organisation_id),
        interaction_id=str(interaction_id),
        user_id=str(user_id or ""),
        object_key=key,
        mime_type=mime,
        kind=KIND[mime],
        size_bytes=len(content),
        filename=_clean_name(filename, mime),
    )

    await cache.aset(_key(upload_id), asdict(upload), timeout=UPLOAD_TTL_SECONDS)

    return upload


async def take_upload(
    *, upload_id: str, organisation_id, interaction_id
) -> PendingUpload:
    raw = await cache.aget(_key(upload_id))
    if not raw:
        raise NotFoundError("That attachment expired. Attach it again.")

    upload = PendingUpload(**raw)
    if upload.organisation_id != str(organisation_id) or upload.interaction_id != str(
        interaction_id
    ):
        raise NotFoundError("That attachment expired. Attach it again.")

    return upload


async def forget_upload(upload_id: str) -> None:
    await cache.adelete(_key(upload_id))


def presign(object_key: str, expires_in: int = 300) -> str | None:
    from apps.interactions.services.transcripts.artifacts import _presign

    return _presign(object_key, expires_in)
