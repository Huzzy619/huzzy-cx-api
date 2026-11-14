"""Read-through cache for backoffice dashboard payloads.

Dashboard builders run a handful of aggregate queries; caching them keeps the
admin index cheap. Payloads must be JSON-serialisable. Cache failures fall back
to building the payload directly so the dashboard never errors on Redis.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone

logger = logging.getLogger(__name__)

KEY_PREFIX = "backoffice:v1"


def cache_key(*parts: object) -> str:
    return ":".join([KEY_PREFIX, timezone.localdate().isoformat(), *map(str, parts)])


def remember_json(
    key: str,
    builder: Callable[[], Any],
    *,
    force: bool = False,
    ttl: int | None = None,
) -> Any:
    ttl = ttl if ttl is not None else settings.BACKOFFICE_CACHE_TTL_SECONDS
    if not force:
        try:
            cached = cache.get(key)
        except Exception:  # noqa: BLE001
            logger.warning("backoffice cache read failed", exc_info=True)
            cached = None
        if cached is not None:
            return json.loads(cached)

    payload = builder()
    encoded = json.dumps(payload, cls=DjangoJSONEncoder)
    try:
        cache.set(key, encoded, ttl)
    except Exception:  # noqa: BLE001
        logger.warning("backoffice cache write failed", exc_info=True)
    return json.loads(encoded)
