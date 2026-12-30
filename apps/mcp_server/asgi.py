"""Entry point: ``uvicorn apps.mcp_server.asgi:application --no-access-log``.

Access logs stay off because sign-in codes pass through this server's URLs.
"""

import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
django.setup()

from apps.mcp_server.auth import sign_in  # noqa: E402
from apps.mcp_server.server import build_server  # noqa: E402
from apps.mcp_server.web import (  # noqa: E402
    DatabasePerRequest,
    KoraPages,
    LimitRegistration,
)

# Stateless, so any copy of the server can answer any request.
application = DatabasePerRequest(
    LimitRegistration(
        KoraPages(build_server(sign_in()).http_app(path="/mcp", stateless_http=True))
    )
)
