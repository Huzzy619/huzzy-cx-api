"""Limits on the phone app's endpoints (MOB-BE-60).

Each endpoint counts calls per signed-in user and per IP address in a fixed
window. Going over answers 429 with Retry-After. The first time a caller goes
over in a window we log a warning, which is what the abuse alert watches.
"""

import logging
from dataclasses import dataclass

from django.conf import settings

from apps.common.cache import cache
from apps.common.exceptions import RateLimitedError
from apps.identity.services import throttle
from apps.identity.services.events import client_meta

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Limit:
    per_user: int | None
    per_ip: int
    window: int  # seconds


LIMITS: dict[str, Limit] = {
    # A phone registers each token kind once per launch or token change.
    "push_register": Limit(per_user=30, per_ip=150, window=3600),
    "push_test": Limit(per_user=5, per_ip=20, window=3600),
    # One step-up per decision; ten in ten minutes is already a lot.
    "step_up": Limit(per_user=10, per_ip=50, window=600),
    # One call per ring shown; a busy agent can see many in ten minutes.
    "ring_delivered": Limit(per_user=120, per_ip=600, window=600),
    # Public: every launch and resume asks once.
    "mobile_config": Limit(per_user=None, per_ip=120, window=60),
    "attestation": Limit(per_user=10, per_ip=50, window=3600),
}


async def check(request, name: str, *, user_id: str | None = None) -> None:
    """Count one call to ``name``. Raises ``RateLimitedError`` when over."""

    if not settings.MOBILE_RATE_LIMITS_ENABLED:
        return
    limit = LIMITS[name]
    ip = client_meta(request)["ip_address"]
    counters = []
    if user_id and limit.per_user:
        counters.append(("user", f"mobile:{name}:user:{user_id}", limit.per_user))
    if ip:
        counters.append(("ip", f"mobile:{name}:ip:{ip}", limit.per_ip))
    for scope, key, allowed in counters:
        try:
            await throttle.hit(key, limit=allowed, window=limit.window)
        except RateLimitedError:
            await _alert_once(name, scope, key, limit.window, user_id)
            raise


async def _alert_once(
    name: str, scope: str, key: str, window: int, user_id: str | None
) -> None:
    if await cache.aadd(f"rate-alert:{key}", 1, timeout=window):
        # No IP in the log: the user id (or nothing) is enough to follow up.
        logger.warning(
            "Mobile rate limit exceeded",
            extra={"limit": name, "scope": scope, "user_id": user_id or ""},
        )
