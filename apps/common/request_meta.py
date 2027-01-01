"""The facts about an HTTP request that services need, without the request itself."""

import uuid
from dataclasses import dataclass
from ipaddress import ip_address

from django.conf import settings

from apps.common.client import (
    WEB_CLIENT,
    ClientInfo,
    client_for,
    device_id_for,
    device_name_for,
)


@dataclass(frozen=True)
class RequestMeta:
    ip: str | None
    user_agent: str
    correlation_id: str
    client: ClientInfo = WEB_CLIENT
    # What the mobile app says about its install; a browser sends neither.
    device_id: str | None = None
    device_name: str = ""


def request_meta(request) -> RequestMeta:
    """Read a Django/Ninja request. ``None`` gives a blank web caller."""

    meta = getattr(request, "META", None) or {}
    return RequestMeta(
        ip=client_ip(meta),
        user_agent=meta.get("HTTP_USER_AGENT", "") or "",
        correlation_id=_correlation_id(request),
        client=client_for(request),
        device_id=device_id_for(request),
        device_name=device_name_for(request),
    )


def client_ip(meta) -> str | None:
    """The caller's address, as seen by the outermost proxy we run.

    Each proxy adds the address it was called from on the right of
    ``X-Forwarded-For``. Anything further left came from the caller, who can
    write whatever they like there, so it is never read.
    """

    connected_from = meta.get("REMOTE_ADDR")
    proxies = settings.TRUSTED_PROXY_COUNT
    if proxies < 1:
        return connected_from

    hops = (meta.get("HTTP_X_FORWARDED_FOR") or "").split(",")
    if len(hops) < proxies:
        return connected_from

    return _plain_address(hops[-proxies]) or connected_from


def _plain_address(value: str) -> str | None:
    """``value`` without a port or brackets, or None if it is no address."""

    text = value.strip()
    if text.startswith("["):
        text = text[1:].partition("]")[0]
    elif text.count(":") == 1:
        text = text.partition(":")[0]

    try:
        return str(ip_address(text))
    except ValueError:
        return None


def _correlation_id(request) -> str:
    existing = getattr(request, "correlation_id", None)
    if existing:
        return str(existing)

    headers = getattr(request, "headers", None)
    header = ""

    if headers is not None:
        header = headers.get("X-Correlation-Id", "") or ""

    return header or str(uuid.uuid4())
