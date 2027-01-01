"""Transaction boundary for async code.

Django 6.1 has no async transaction API, and ``transaction.atomic()`` around
awaited ORM calls is not reliable: each awaited query may run on a different
thread and connection. A transactional unit of work is therefore a short
*sync* function, run whole on the thread-sensitive executor so every query in
it shares one connection and one transaction.

Use ``@atomic_core`` only when you need a real transaction, for example:

- Several rows that must commit or roll back together
- ``select_for_update`` then write
- State change + outbox (or audit) in one commit
- Nesting via ``other_core.sync(...)`` so two cores share one transaction

Do **not** wrap:

- Read-only queries / aggregations (use async ORM: ``aget``, ``async for``, …)
- A single ``acreate`` / ``asave`` / ``aupdate`` with no related writes
- “I need sync ORM from async” — that is not a transaction; use async ORM
  (or a plain sync helper called with ``.sync`` only from another core)

Rules for an ``@atomic_core`` function:

- Plain sync ORM only; no ``await``, no network I/O.
- ``select_for_update()`` rows that are read and then written; lock several
  rows in sorted primary-key order to avoid deadlocks.
- Write outbox rows here, in the same transaction as the state change.
- Use ``transaction.on_commit()`` for simple post-commit side effects, or do
  them in the async caller after the core returns.
"""

from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Protocol, cast

from asgiref.sync import sync_to_async
from django.db import DEFAULT_DB_ALIAS, connection, connections, transaction


class AtomicCore[**P, R](Protocol):
    """An async transactional core with a synchronous same-transaction entry."""

    def __call__(self, *args: P.args, **kwargs: P.kwargs) -> Awaitable[R]: ...

    def sync(self, *args: P.args, **kwargs: P.kwargs) -> R: ...


def atomic_core[**P, R](fn: Callable[P, R]) -> AtomicCore[P, R]:
    """Turn a sync function into an awaitable that runs it in one transaction.

    The undecorated, transaction-wrapped function stays reachable as
    ``.sync`` for callers that already hold a transaction on the same thread
    (other cores).
    """

    atomic_fn = transaction.atomic(fn)

    @wraps(fn)
    async def runner(*args: P.args, **kwargs: P.kwargs) -> R:
        return await sync_to_async(atomic_fn, thread_sensitive=True)(*args, **kwargs)

    runner.sync = atomic_fn  # type: ignore[attr-defined]

    return cast(AtomicCore[P, R], runner)


async def release_db_connection() -> None:
    """Give this request's pooled connection back before a slow external call.

    Django otherwise returns it only when the request finishes, so a request
    waiting on a tool, a model or a provider would keep a pool slot all that
    time. The next query borrows a connection again.

    Call it just before the network await, after the last ORM or vault read.
    It does nothing without a pool or inside a transaction.
    """

    # Read the settings, not ``connection``: touching that here, on the event
    # loop's thread, would create a wrapper the worker thread cannot use.
    if not connections.settings[DEFAULT_DB_ALIAS].get("OPTIONS", {}).get("pool"):
        return
    await sync_to_async(_release_pooled_connection, thread_sensitive=True)()


def _release_pooled_connection() -> None:
    if not connection.in_atomic_block:
        connection.close()
