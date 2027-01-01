"""MinIO/S3 storage for original knowledge uploads.

Required for uploads and URL imports: the background conversion reads from it.
"""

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


class StorageError(Exception):
    """The stored original could not be read."""


def read_original(object_key: str) -> bytes:
    client = _s3_client()
    if client is None:
        raise StorageError("Object storage is not configured.")

    bucket = getattr(settings, "RECORDINGS_BUCKET", "recordings")

    try:
        return client.get_object(Bucket=bucket, Key=object_key)["Body"].read()
    except Exception as exc:  # noqa: BLE001 - botocore raises many types
        raise StorageError(f"Could not read {object_key}.") from exc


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
        from apps.interactions.services.transcripts.artifacts import (
            _s3_client as factory,
        )

        return factory()
    except Exception:  # noqa: BLE001
        return None
