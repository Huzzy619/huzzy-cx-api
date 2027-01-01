"""Housekeeping for the read-model cache layer."""

import logging

from django.conf import settings

from apps.common.cache_layer import keys
from apps.common.cache_layer.backends import redis_backend
from apps.common.tasks import shared_task

logger = logging.getLogger(__name__)

# Keys examined per run; enough to notice a leak without scanning everything.
SAMPLE_SIZE = 5000


@shared_task(name="workers.cache_tasks.audit_cache_ttls")
def audit_cache_ttls() -> int:
    """Log cache keys that have no TTL. There should never be any.

    The cache shares Redis with locks and presence and relies on TTLs instead
    of an eviction policy, so a key without one is a leak.
    """

    if not settings.CACHE_LAYER_ENABLED:
        return 0

    leaked = redis_backend.keys_without_ttl(keys.everything_pattern(), SAMPLE_SIZE)
    for key in leaked:
        logger.error("cache_key_without_ttl key=%s", key)

    return len(leaked)
