"""Which Redis each job uses, and the TLS options managed Redis needs.

One ``REDIS_URL`` serves everything by default. A managed setup can split the
jobs by setting any of:

- ``REDIS_CACHE_URL``: Django cache and the read-model cache layer. Safe to
  run with an eviction policy.
- ``REDIS_CHANNELS_URL``: the Channels layer (WebSocket fan-out).
- ``REDIS_STATE_URL``: routing locks, idempotency keys and frame buffers. Must
  not evict.

Each falls back to ``REDIS_URL`` when blank, read at call time so tests that
override ``REDIS_URL`` still reach every client. TLS is chosen by URL scheme:
use ``rediss://`` for managed Redis (Upstash, ElastiCache, Redis Cloud, Azure).
"""

import ssl
from typing import Literal

Purpose = Literal["cache", "channels", "state"]


def redis_url(purpose: Purpose) -> str:
    from django.conf import settings

    specific = getattr(settings, f"REDIS_{purpose.upper()}_URL", "")
    return specific or settings.REDIS_URL


def celery_redis_ssl(url: str) -> dict | None:
    """Celery refuses a ``rediss://`` URL unless certificate checking is set.

    Returns the ``*_use_ssl`` option for a TLS URL that does not already carry
    ``ssl_cert_reqs`` in its query string, otherwise ``None``.
    """

    if not url.startswith("rediss://") or "ssl_cert_reqs" in url:
        return None
    return {"ssl_cert_reqs": ssl.CERT_REQUIRED}
