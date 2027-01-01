"""Which client is calling (MOB-BE-03).

The mobile app sends ``X-Kora-Client: mobile/<version> (<ios|android>)``. The parsed
value is set on ``request.client`` by :class:`ClientMiddleware`; anything else is a
web client. Mobile builds below ``MOBILE_MIN_VERSION`` for their platform get
``426 Upgrade Required`` with the store link, except on paths that must keep
working for an outdated app (health, the mobile config).
"""

import re
from dataclasses import dataclass

from django.conf import settings
from django.http import JsonResponse

from apps.common.middleware import _DualModeMiddleware

CLIENT_HEADER = "X-Kora-Client"
DEVICE_ID_HEADER = "X-Kora-Device-Id"
DEVICE_NAME_HEADER = "X-Kora-Device-Name"

_HEADER_RE = re.compile(
    r"^(?P<kind>[a-z]+)/(?P<version>\d+(?:\.\d+){0,2})(?:\s*\((?P<platform>[a-z]+)\))?$"
)
_PLATFORMS = {"ios", "android"}
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_UPGRADE_EXEMPT = ("/healthz", "/readyz", "/api/v1/mobile/")


@dataclass(frozen=True)
class ClientInfo:
    kind: str  # "web" | "mobile"
    version: str | None = None
    platform: str | None = None  # "ios" | "android" for mobile

    @property
    def is_mobile(self) -> bool:
        return self.kind == "mobile"


WEB_CLIENT = ClientInfo(kind="web")


def parse_client_header(value: str | None) -> ClientInfo:
    """Parse ``mobile/1.4.2 (ios)``. Unknown or malformed values are web clients."""

    match = _HEADER_RE.match((value or "").strip())
    if not match or match["kind"] != "mobile" or match["platform"] not in _PLATFORMS:
        return WEB_CLIENT

    return ClientInfo(
        kind="mobile", version=match["version"], platform=match["platform"]
    )


def version_tuple(version: str) -> tuple[int, int, int]:
    parts = [int(p) for p in version.split(".")[:3]]
    return (*parts, *[0] * (3 - len(parts)))  # type: ignore[return-value]


def client_for(request) -> ClientInfo:
    client = getattr(request, "client", None)
    if isinstance(client, ClientInfo):
        return client

    return parse_client_header(getattr(request, "headers", {}).get(CLIENT_HEADER))


def device_id_for(request) -> str | None:
    """The app's install id: mobile clients only, and only if well formed."""

    if not client_for(request).is_mobile:
        return None

    value = (getattr(request, "headers", {}).get(DEVICE_ID_HEADER) or "").strip()
    return value if _DEVICE_ID_RE.match(value) else None


def device_name_for(request) -> str:
    return (getattr(request, "headers", {}).get(DEVICE_NAME_HEADER) or "").strip()[:120]


def upgrade_required(client: ClientInfo) -> dict | None:
    """The 426 body when this mobile build is below the platform minimum, else None."""

    if not client.is_mobile or not client.version or not client.platform:
        return None

    minimum = (getattr(settings, "MOBILE_MIN_VERSION", {}) or {}).get(client.platform)
    if not minimum or version_tuple(client.version) >= version_tuple(minimum):
        return None

    store_url = (getattr(settings, "MOBILE_STORE_URLS", {}) or {}).get(
        client.platform, ""
    )
    return {
        "detail": "This version of the app is no longer supported. Please update.",
        "code": "upgrade_required",
        "min_version": minimum,
        "store_url": store_url,
    }


class ClientMiddleware(_DualModeMiddleware):
    """Sets ``request.client``; answers 426 for unsupported mobile builds."""

    def _begin(self, request):
        request.client = parse_client_header(request.headers.get(CLIENT_HEADER))
        if request.path.startswith(_UPGRADE_EXEMPT):
            return None

        body = upgrade_required(request.client)
        return JsonResponse(body, status=426) if body else None

    def handle(self, request, get_response):
        return self._begin(request) or get_response(request)

    async def ahandle(self, request, get_response):
        return self._begin(request) or await get_response(request)
