"""Transaction boundary for async code.

Django 6.1 has no async transaction API, and ``transaction.atomic()`` around
awaited ORM calls is not reliable: each awaited query may run on a different
thread and connection. A transactional unit of work is therefore a short
*sync* function, run whole on the thread-sensitive executor so every query in
it shares one connection and one transaction.

Rules for an ``@atomic_core`` function:

- Plain sync ORM only; no ``await``, no network I/O.
- ``select_for_update()`` rows that are read and then written; lock several
  rows in sorted primary-key order to avoid deadlocks.
- Write outbox rows here, in the same transaction as the state change.
- Use ``transaction.on_commit()`` for simple post-commit side effects, or do
  them in the async caller after the core returns.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import wraps

from asgiref.sync import sync_to_async
from django.db import transaction


def atomic_core[**P, R](fn: Callable[P, R]) -> Callable[P, Awaitable[R]]:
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
    return runner
