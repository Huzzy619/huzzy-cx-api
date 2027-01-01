"""Three small wrappers around the MCP server's web app.

``DatabasePerRequest`` does what Django does for its own requests: a thread for
each one's queries, and the connection handed back at the end.
``KoraPages`` puts our name on the sign-in pages FastMCP renders.
``LimitRegistration`` keeps strangers from filling Redis: apps register before
anyone has signed in.
"""

import base64
import re
from pathlib import Path

from asgiref.sync import ThreadSensitiveContext, sync_to_async
from django.db import connections
from fastmcp.utilities.ui import FASTMCP_LOGO_URL
from mcp.server.transport_security import RequestBodyLimitMiddleware
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse

from apps.common.exceptions import RateLimitedError
from apps.common.request_meta import client_ip
from apps.identity.services.sign_in import throttle

REGISTRATION_BYTES = 64 * 1024
# Hosted AI apps register many people from one address, so this is generous.
REGISTRATIONS_A_MINUTE = 60

LOGO = (
    "data:image/svg+xml;base64,"
    + base64.b64encode((Path(__file__).parent / "kora-mark.svg").read_bytes()).decode()
)

_HELP = re.compile(
    r'<div class="help-link-container">.*?</span>\s*</span>\s*</div>', re.S
)


def branded(html: str) -> str:
    return (
        _HELP.sub("", html)
        .replace("wants to access the MCP server", "wants to use")
        .replace(
            "Please ensure you recognize the callback address below.",
            "Only continue if you started this from your own AI app and know the "
            "address below. Next, you'll sign in and choose a workspace.",
        )
        .replace("Application Access Request", "Connect an app to Kora")
        .replace("Credentials will be sent to:", "Access will be sent to:")
        .replace(FASTMCP_LOGO_URL, LOGO)
        .replace('alt="FastMCP"', 'alt="Kora"')
        .replace("FastMCP", "Kora")
    )


class DatabasePerRequest:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        async with ThreadSensitiveContext():
            try:
                await self.app(scope, receive, send)
            finally:
                await sync_to_async(connections.close_all, thread_sensitive=True)()


class KoraPages:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        start = None
        body = b""

        async def rewrite(message):
            nonlocal start, body

            if message["type"] == "http.response.start":
                headers = dict(message["headers"])
                if headers.get(b"content-type", b"").startswith(b"text/html"):
                    start = message
                    return

            if start is None:
                await send(message)
                return

            body += message.get("body", b"")

            if message.get("more_body"):
                return

            page = branded(body.decode()).encode()
            start["headers"] = [
                (key, str(len(page)).encode() if key == b"content-length" else value)
                for key, value in start["headers"]
            ]
            await send(start)
            await send({"type": "http.response.body", "body": page})

        await self.app(scope, receive, rewrite)


class LimitRegistration:
    def __init__(self, app):
        self.app = app
        self.small_only = RequestBodyLimitMiddleware(app, REGISTRATION_BYTES)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].rstrip("/") != "/register":
            return await self.app(scope, receive, send)

        address = client_ip(
            {
                "REMOTE_ADDR": (scope.get("client") or [None])[0],
                "HTTP_X_FORWARDED_FOR": Headers(scope=scope).get("x-forwarded-for"),
            }
        )

        try:
            await throttle.hit(
                f"mcp-register:{address}", limit=REGISTRATIONS_A_MINUTE, window=60
            )
        except RateLimitedError:
            refusal = PlainTextResponse("Too many requests.", status_code=429)
            return await refusal(scope, receive, send)

        await self.small_only(scope, receive, send)
