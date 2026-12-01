"""ASGI entrypoint.

Serves HTTP through Django and real-time agent operations over WebSocket.
The Django app is initialised first so consumer imports can safely load models.
"""

import os
from typing import Any, cast

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")

django_application = get_asgi_application()

from channels.routing import ProtocolTypeRouter, URLRouter  # noqa: E402
from django.urls import path  # noqa: E402

from apps.agents.consumers import AgentOpsConsumer  # noqa: E402
from apps.agents.consumers_workspace import WorkspaceConsumer  # noqa: E402
from apps.common.ws import websocket_application  # noqa: E402

websocket_urlpatterns = [
    path("ws/agents/", cast(Any, AgentOpsConsumer.as_asgi())),
    path("ws/v1/workspace", cast(Any, WorkspaceConsumer.as_asgi())),
]

application = ProtocolTypeRouter(
    {
        "http": django_application,
        # Origin guard, then routing. Consumers authenticate via SecureConsumer:
        # first-frame auth or an Authorization header, never a URL token.
        "websocket": websocket_application(URLRouter(websocket_urlpatterns)),
    }
)
