"""The voice clips in S3 (AK22). The same store the call recordings use, under
their own prefix. Clips are small and never change under a key, so each
process keeps the ones it has read."""

import logging
from functools import lru_cache

from django.conf import settings

logger = logging.getLogger(__name__)

PREFIX = "assistant-voices/"


class ClipError(Exception):
    """The clip could not be stored or read."""


def _client():
    from apps.interactions.services.transcripts.artifacts import _s3_client

    client = _s3_client()
    if client is None:
        raise ClipError("Object storage is not configured.")

    return client


def put_clip(key: str, data: bytes) -> None:
    try:
        _client().put_object(
            Bucket=settings.ASSISTANT_VOICE_BUCKET,
            Key=key,
            Body=data,
            ContentType="audio/mpeg",
            CacheControl="public, max-age=31536000, immutable",
        )
    except ClipError:
        raise
    except Exception as exc:  # noqa: BLE001 - botocore raises many types
        raise ClipError(f"Could not store {key}.") from exc


@lru_cache(maxsize=64)
def get_clip(key: str) -> bytes:
    try:
        reply = _client().get_object(Bucket=settings.ASSISTANT_VOICE_BUCKET, Key=key)
        return reply["Body"].read()
    except ClipError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read voice clip %s", key, exc_info=True)
        raise ClipError(f"Could not read {key}.") from exc
