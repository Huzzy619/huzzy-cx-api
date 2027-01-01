"""Persist inbound media to object storage."""

import logging
import uuid

from asgiref.sync import sync_to_async
from django.conf import settings

from apps.common.db import release_db_connection
from apps.common.exceptions import ValidationError
from apps.integrations.services.security.egress import (
    assert_egress_allowed,
    guarded_client,
)
from apps.messaging.models import Message, MessageAsset
from apps.messaging.services.attachments.file_types import real_type

logger = logging.getLogger(__name__)


MAX_FILE_BYTES = 16 * 1024 * 1024


async def fetch_url(url: str) -> tuple[bytes, str]:
    """A file a customer's chat system gave by link: public hosts only."""

    await assert_egress_allowed(url)
    await release_db_connection()
    content = bytearray()

    # A redirect could lead to a private address, so none is followed.
    async with (
        guarded_client(timeout=30, follow_redirects=False) as client,
        client.stream("GET", url) as response,
    ):
        response.raise_for_status()

        if response.is_redirect:
            raise ValidationError("The file's link redirects.")

        async for chunk in response.aiter_bytes():
            content += chunk
            if len(content) > MAX_FILE_BYTES:
                raise ValidationError("The file is too large.")

    mime = response.headers.get("content-type", "application/octet-stream")
    return bytes(content), mime


async def store_message_bytes(
    *,
    organisation_id,
    message: Message,
    content: bytes,
    mime_type: str = "application/octet-stream",
    provider_media_id: str = "",
) -> MessageAsset:
    mime_type = real_type(content or b"", mime_type or "")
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
        mime_type=mime_type,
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
        from apps.interactions.services.transcripts.artifacts import (
            _s3_client as factory,
        )

        return factory()
    except Exception:
        return None
