"""Persist inbound media to object storage."""

import logging
import uuid

from asgiref.sync import sync_to_async
from django.conf import settings

from apps.common.db import release_db_connection
from apps.messaging.models import Message, MessageAsset

logger = logging.getLogger(__name__)


async def store_message_bytes(
    *,
    organisation_id,
    message: Message,
    content: bytes,
    mime_type: str = "application/octet-stream",
    provider_media_id: str = "",
) -> MessageAsset:
    key = (
        f"messaging/{organisation_id}/{message.interaction_id}/"
        f"{message.id}/{uuid.uuid4().hex}"
    )
    if content:
        await release_db_connection()
        await sync_to_async(_upload, thread_sensitive=False)(
            key=key, content=content, mime_type=mime_type
        )
    return await MessageAsset.objects.acreate(
        organisation_id=organisation_id,
        message=message,
        object_key=key,
        mime_type=mime_type or "",
        size_bytes=len(content or b""),
        provider_media_id=provider_media_id[:128],
    )


def _upload(*, key: str, content: bytes, mime_type: str) -> None:
    client = _s3_client()
    if client is None:
        return
    bucket = getattr(settings, "RECORDINGS_BUCKET", "recordings")
    try:
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=content,
            ContentType=mime_type or "application/octet-stream",
        )
    except Exception:
        logger.exception("Failed to upload message asset %s", key)


def _s3_client():
    try:
        from apps.interactions.services.artifacts import _s3_client as factory

        return factory()
    except Exception:
        return None
