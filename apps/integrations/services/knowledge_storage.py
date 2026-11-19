"""Optional MinIO/S3 storage for original knowledge uploads."""

import logging
import uuid

from django.conf import settings

logger = logging.getLogger(__name__)


def store_original(
    *,
    organisation_id,
    source_id,
    document_id,
    data: bytes,
    content_type: str,
    filename: str,
) -> str:
    client = _s3_client()
    if client is None or not data:
        return ""
    safe_name = (filename or "upload").replace("/", "_")[:120]
    key = (
        f"knowledge/{organisation_id}/{source_id}/{document_id}/"
        f"{uuid.uuid4().hex}_{safe_name}"
    )
    bucket = getattr(settings, "RECORDINGS_BUCKET", "recordings")
    try:
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=data,
            ContentType=content_type or "application/octet-stream",
        )
    except Exception:  # noqa: BLE001
        logger.exception("Failed to store knowledge original %s", key)
        return ""
    return key


def delete_original(object_key: str) -> None:
    if not object_key:
        return
    client = _s3_client()
    if client is None:
        return
    bucket = getattr(settings, "RECORDINGS_BUCKET", "recordings")
    try:
        client.delete_object(Bucket=bucket, Key=object_key)
    except Exception:  # noqa: BLE001
        logger.exception("Failed to delete knowledge original %s", object_key)


def _s3_client():
    try:
        from apps.interactions.services.artifacts import _s3_client as factory

        return factory()
    except Exception:  # noqa: BLE001
        return None
