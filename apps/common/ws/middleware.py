"""Connection-level guards that run before any consumer.

Authentication itself lives in ``SecureConsumer`` so header and first-frame
auth share one code path. This layer only:

- rejects browser connections from origins we do not serve, and
- flags clients that still put a token in the query string. The token is never
  read from there; the warning exists so stale clients show up in logs.
"""

import logging
from urllib.parse import parse_qs, urlparse

from channels.security.websocket import WebsocketDenier
from django.conf import settings

from apps.common.client import parse_client_header

logger = logging.getLogger(__name__)


def _normalise_origin(origin: str | None) -> str | None:
    if not origin:
        return None

    parsed = urlparse(origin)
    if not parsed.scheme or not parsed.netloc:
        return None

    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def allowed_origins() -> set[str]:
    sources = [
        *getattr(settings, "CORS_ALLOWED_ORIGINS", []),
        *getattr(settings, "CSRF_TRUSTED_ORIGINS", []),
        *getattr(settings, "WEBSOCKET_ALLOWED_ORIGINS", []),
        getattr(settings, "FRONTEND_URL", None),
    ]
    return {o for o in (_normalise_origin(s) for s in sources) if o}


def header(scope, name: bytes) -> str:
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return value.decode("latin-1")
    return ""


def bearer_from_headers(scope) -> str | None:
    """``Authorization: Bearer <token>`` for non-browser clients."""

    raw = header(scope, b"authorization")
    if raw[:7].lower() == "bearer ":
        return raw[7:].strip() or None

    return None


class WebSocketOriginGuard:
    """Deny cross-site browser sockets.

    Header-auth clients send no Origin. The mobile app's runtime sets Origin to the
    socket's own host, so a well-formed ``X-Kora-Client: mobile/…`` skips the check
    (MOB-BE-20): browsers cannot add custom headers to a WebSocket handshake, so the
    header cannot be used by a hostile page. Authentication is unchanged.
    """

    def __init__(self, inner) -> None:
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "websocket":
            return await self.inner(scope, receive, send)

        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        if "token" in query:
            logger.warning(
                "WebSocket client sent a query-string token; ignored. path=%s",
                scope.get("path"),
            )

        origin = header(scope, b"origin")
        native = parse_client_header(header(scope, b"x-kora-client")).is_mobile
        if origin and not native and _normalise_origin(origin) not in allowed_origins():
            logger.info(
                "Rejected WebSocket from untrusted origin=%s path=%s",
                origin,
                scope.get("path"),
            )
            return await WebsocketDenier.as_asgi()(scope, receive, send)

        return await self.inner(scope, receive, send)


def websocket_application(inner):
    """Wrap the websocket URLRouter with every connection-level guard."""

    return WebSocketOriginGuard(inner)
