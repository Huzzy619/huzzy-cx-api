"""``GET /api/v1/mobile/config`` (MOB-BE-04, MOB-ARCH-50).

Public, so an outdated or signed-out app can still learn the minimum version
(the path is exempt from the 426 middleware). With a valid user token it also
returns feature flags, kill switches, polling intervals and support links.
"""

from django.conf import settings
from ninja import Router, Schema

from apps.common import rate_limits
from apps.common.client import client_for
from apps.common.security import UniversalAuthBearer

router = Router(tags=["mobile"])
_user_bearer = UniversalAuthBearer(allow_api_keys=False)


class MobileConfigOut(Schema):
    min_version: dict[str, str]
    store_url: str
    signed_in: bool
    flags: dict[str, bool] = {}
    kill_switches: list[str] = []
    polling_seconds: dict[str, int] = {}
    support: dict[str, str] = {}


@router.get("/config", auth=None, response=MobileConfigOut)
async def mobile_config(request):
    """What the phone app must know before sign-in: the oldest version allowed, store
    links and feature switches.

    Used by: mobile app start (update prompt, feature switches).
    """

    await rate_limits.check(request, "mobile_config")
    client = client_for(request)
    store_urls = getattr(settings, "MOBILE_STORE_URLS", {}) or {}
    body: dict = {
        "min_version": dict(getattr(settings, "MOBILE_MIN_VERSION", {}) or {}),
        "store_url": store_urls.get(client.platform or "", ""),
        "signed_in": False,
    }

    try:
        principal = await _user_bearer(request)
    except Exception:  # noqa: BLE001 - a bad token just means the public answer
        principal = None

    if principal is None:
        return body

    body.update(
        signed_in=True,
        flags={
            str(k): bool(v)
            for k, v in (getattr(settings, "MOBILE_FEATURE_FLAGS", {}) or {}).items()
        },
        kill_switches=[
            str(v) for v in getattr(settings, "MOBILE_KILL_SWITCHES", []) or []
        ],
        polling_seconds=dict(getattr(settings, "MOBILE_POLLING_SECONDS", {}) or {}),
        support=dict(getattr(settings, "MOBILE_SUPPORT_LINKS", {}) or {}),
    )

    return body
