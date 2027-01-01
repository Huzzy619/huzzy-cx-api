"""PostgreSQL backend that never strands a pooled connection.

psycopg_pool counts lent connections and only lowers the count on ``putconn``.
Django returns a pooled connection when it closes the wrapper, normally at the
end of each request. If a request's worker thread exits first (a cancelled
request whose cleanup could not run, for example), the thread's DatabaseWrapper
is garbage-collected, psycopg closes the socket, and the pool still believes the
connection is out. After ``max_size`` such losses every request fails with
``PoolTimeout``.

Each connection taken from the pool gets a finalizer tied to its wrapper. A
normal close detaches it; if the wrapper is collected first, the finalizer hands
the still-open connection back to the pool, which rolls back any open
transaction before reusing it.
"""

import logging
import weakref
from typing import Any

from django.db.backends.postgresql import base

logger = logging.getLogger(__name__)


def _return_abandoned(pool, conn) -> None:
    logger.warning("Returning a pooled DB connection abandoned by a finished thread")
    try:
        pool.putconn(conn)
    except Exception:  # noqa: BLE001 - a finalizer must not raise
        logger.exception("Could not return an abandoned pooled DB connection")


class DatabaseWrapper(base.DatabaseWrapper):
    # Defined by Django, but missing from the type stubs.
    pool: Any

    _pool_finalizer: weakref.finalize | None = None

    def get_new_connection(self, conn_params):
        connection = super().get_new_connection(conn_params)

        if self.pool:
            self._pool_finalizer = weakref.finalize(
                self, _return_abandoned, self.pool, connection
            )

        return connection

    def _close(self):
        finalizer, self._pool_finalizer = self._pool_finalizer, None
        if finalizer is not None:
            finalizer.detach()

        super()._close()  # pyright: ignore[reportAttributeAccessIssue]
