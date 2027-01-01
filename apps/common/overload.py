"""Turn requests away early when this process has too many waiting.

A process answers one thing at a time. Past its limit the queue only grows, so
everyone waits longer and longer. Refusing the newest requests with a 503 keeps
the rest quick.

The check runs before Django (config/asgi.py). As a Django middleware it did not
help under load: a refused request cost nearly as much as an answered one.

Some requests are never refused: the health checks, signing in and staying
signed in, the voice and workflow workers in the middle of a conversation, and
messages arriving from providers.
"""

import json
import re

from corsheaders.conf import conf as cors
from django.conf import settings
from django.http import JsonResponse

RETRY_AFTER_SECONDS = 2
BUSY = {
    "code": "server_busy",
    "message": "Kora is busy right now. Try again in a moment.",
    "context": {"retry_after": RETRY_AFTER_SECONDS},
}
_ALWAYS_ANSWERED = re.compile(
    r"^/(healthz|readyz)$|^/api/v1/(auth|webhooks)/|^/api/v1/([^/]+/)?internal/"
)


def busy_response() -> JsonResponse:
    response = JsonResponse(BUSY, status=503)
    response["Retry-After"] = str(RETRY_AFTER_SECONDS)
    return response


def _cors_headers(scope) -> list[tuple[bytes, bytes]]:
    """Let the console read the refusal; without these it sees a network error."""

    origin = dict(scope["headers"]).get(b"origin", b"").decode("latin-1")
    allowed = origin and (
        cors.CORS_ALLOW_ALL_ORIGINS
        or origin in cors.CORS_ALLOWED_ORIGINS
        or any(re.match(rule, origin) for rule in cors.CORS_ALLOWED_ORIGIN_REGEXES)
    )
    if not allowed:
        return []

    return [
        (b"access-control-allow-origin", origin.encode("latin-1")),
        (b"access-control-allow-credentials", b"true"),
        (b"vary", b"origin"),
    ]


class OverloadGuard:
    """Counts requests until their response starts, so a long stream costs nothing."""

    def __init__(self, app):
        self.app = app
        self.waiting = 0

    def _refuses(self, scope) -> bool:
        return (
            0 < settings.MAX_WAITING_REQUESTS <= self.waiting
            # A browser asks permission first; refusing that hides the real answer.
            and scope["method"] != "OPTIONS"
            and not _ALWAYS_ANSWERED.match(scope["path"])
        )

    async def __call__(self, scope, receive, send):
        if self._refuses(scope):
            await self._refuse(scope, send)
            return

        self.waiting += 1
        counted = True

        def answered():
            nonlocal counted
            if counted:
                counted = False
                self.waiting -= 1

        async def send_and_count(message):
            if message["type"] == "http.response.start":
                answered()
            await send(message)

        try:
            await self.app(scope, receive, send_and_count)
        finally:
            answered()

    async def _refuse(self, scope, send) -> None:
        headers = [
            (b"content-type", b"application/json"),
            (b"retry-after", str(RETRY_AFTER_SECONDS).encode()),
            *_cors_headers(scope),
        ]

        await send({"type": "http.response.start", "status": 503, "headers": headers})
        await send({"type": "http.response.body", "body": json.dumps(BUSY).encode()})
