"""Where LangGraph keeps Ask Kora's checkpoints: a schema of the main database.

The schema and LangGraph's tables are created by a migration
(``0002_checkpoint_schema``), so deploys own them and requests never run
DDL. The runtime and the migration build their connection from the same
Django database settings, so they always agree on the database.
"""

from typing import Any

from django.conf import settings

# Connection options that psycopg accepts from Django's database OPTIONS.
_PSYCOPG_OPTIONS = ("sslmode", "sslrootcert", "sslcert", "sslkey")


def conninfo(settings_dict: dict[str, Any] | None = None) -> dict[str, Any]:
    """psycopg connection keywords for the database in ``settings_dict``
    (default: the ``default`` database), with the checkpoint schema first on
    the search path."""

    db = settings_dict or settings.DATABASES["default"]
    options = db.get("OPTIONS", {})

    params: dict[str, Any] = {
        "dbname": db["NAME"],
        "user": db.get("USER") or None,
        "password": db.get("PASSWORD") or None,
        "host": db.get("HOST") or None,
        "port": db.get("PORT") or None,
        "options": f"-c search_path={settings.ASSISTANT_CHECKPOINT_SCHEMA}",
    }

    params.update({key: options[key] for key in _PSYCOPG_OPTIONS if key in options})

    return {key: value for key, value in params.items() if value is not None}


def create_checkpoint_tables(settings_dict: dict[str, Any]) -> None:
    """Create the schema and run LangGraph's own table migrations in it.

    LangGraph builds some indexes ``CONCURRENTLY``, which can't run in a
    transaction, so this uses its own autocommit connection.
    """

    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg import sql
    from psycopg.rows import dict_row

    schema = settings.ASSISTANT_CHECKPOINT_SCHEMA
    params = {**conninfo(settings_dict), "autocommit": True, "row_factory": dict_row}
    with psycopg.connect(**params) as conn:
        conn.execute(
            sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema))
        )
        PostgresSaver(conn).setup()  # type: ignore[arg-type]
