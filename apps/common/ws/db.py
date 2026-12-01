"""Shared behaviour for WebSocket consumers.

Django hands a pooled DB connection back when an HTTP request finishes. A
WebSocket never finishes in that sense, so a consumer that used the async ORM
kept its thread's connection for as long as the socket stayed open. With
``DB_POOL_MAX_SIZE=10``, ten open console tabs starved every HTTP request
(``PoolTimeout: couldn't get a connection``).
"""

from asgiref.sync import sync_to_async
from django.db import connections


def _close_open_connections() -> None:
    for conn in connections.all(initialized_only=True):
        if conn.connection is not None and not conn.in_atomic_block:
            conn.close()


# Thread-sensitive, so it runs on the same thread the consumer's async ORM
# calls used and closes (returns to the pool) that thread's connection.
release_db_connections = sync_to_async(_close_open_connections, thread_sensitive=True)


class ReleasesDbConnections:
    """Consumer mixin: return DB connections after every handled event."""

    async def dispatch(self, message):  # type: ignore[no-untyped-def]
        try:
            await super().dispatch(message)  # type: ignore[misc]
        finally:
            await release_db_connections()
