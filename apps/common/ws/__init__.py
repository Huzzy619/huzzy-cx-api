"""WebSocket plumbing shared by every consumer.

- ``SecureConsumer``: authenticated, heartbeat-monitored, validated base.
- ``WebSocketOriginGuard``: rejects untrusted origins; tokens never ride the URL.
- ``ReleasesDbConnections``: returns pooled DB connections after each event.
"""

from apps.common.ws import buffer
from apps.common.ws.codes import CloseCode
from apps.common.ws.consumer import SecureConsumer
from apps.common.ws.db import ReleasesDbConnections, release_db_connections
from apps.common.ws.middleware import WebSocketOriginGuard, websocket_application

__all__ = [
    "buffer",
    "CloseCode",
    "ReleasesDbConnections",
    "SecureConsumer",
    "WebSocketOriginGuard",
    "release_db_connections",
    "websocket_application",
]
