"""The facts about an HTTP request that services need, without the request itself."""

import uuid
from dataclasses import dataclass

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
        ip=meta.get("REMOTE_ADDR"),
        user_agent=meta.get("HTTP_USER_AGENT", "") or "",
        correlation_id=_correlation_id(request),
        client=client_for(request),
        device_id=device_id_for(request),
        device_name=device_name_for(request),
    )


def _correlation_id(request) -> str:
    existing = getattr(request, "correlation_id", None)
    if existing:
        return str(existing)
    headers = getattr(request, "headers", None)
    header = ""
    if headers is not None:
        header = headers.get("X-Correlation-Id", "") or ""
    return header or str(uuid.uuid4())
