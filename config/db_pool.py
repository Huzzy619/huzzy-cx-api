"""Opt-in psycopg connection pool for processes that serve ASGI requests.

Only the API sets ``DB_POOL_MAX_SIZE``. Celery forks its workers, so it keeps
persistent connections instead.

A pooled connection is returned when a request finishes. Code that queries and
then waits on the network gives it back first with
``apps.common.db.release_db_connection``.
"""

from typing import Any


def apply_db_pool(
    db: dict[str, Any], *, max_size: int, min_size: int, timeout: float
) -> None:
    """Turn on Django's pool in ``db``. A ``max_size`` of 0 changes nothing."""

    if max_size <= 0:
        return
    # Hands back connections a dead thread was still holding (see the module).
    if db.get("ENGINE", "").endswith("postgresql"):
        db["ENGINE"] = "config.db_backend"

    # Django refuses a pool together with persistent connections.
    db["CONN_MAX_AGE"] = 0
    db["CONN_HEALTH_CHECKS"] = True
    db["OPTIONS"] = {
        **db.get("OPTIONS", {}),
        "pool": {
            "min_size": min(min_size, max_size),
            "max_size": max_size,
            "timeout": timeout,
        },
    }


def apply_managed_db_options(
    db: dict[str, Any],
    *,
    sslmode: str,
    sslrootcert: str,
    external_pooler: bool,
) -> None:
    """Settings managed Postgres needs (Neon, RDS, Supabase, Cloud SQL).

    ``sslmode`` and ``sslrootcert`` fill in only what the URL left out, so a
    ``?sslmode=`` in ``DATABASE_URL`` still wins.

    ``external_pooler`` is for PgBouncer in transaction mode (Neon's pooled
    host, Supabase's pooler, RDS Proxy). Server-side cursors do not survive a
    transaction boundary there, and pooling twice only wastes connections, so
    both are turned off. Call this after ``apply_db_pool``.
    """

    options = dict(db.get("OPTIONS", {}))

    if sslmode:
        options.setdefault("sslmode", sslmode)
    if sslrootcert:
        options.setdefault("sslrootcert", sslrootcert)

    if external_pooler:
        options.pop("pool", None)
        db["DISABLE_SERVER_SIDE_CURSORS"] = True
        if db.get("ENGINE") == "config.db_backend":
            db["ENGINE"] = "django.db.backends.postgresql"

    db["OPTIONS"] = options
