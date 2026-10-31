"""Durable LangGraph checkpointer factory.

Voice sessions are long-lived and must survive a worker restart. When
``LANGGRAPH_DB_URL`` is set the supervisor graph uses a PostgreSQL checkpointer
so conversational state is durable; otherwise it falls back to in-memory (dev).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from voice_worker.config import get_settings

if TYPE_CHECKING:
    from langgraph.checkpoint.base import BaseCheckpointSaver

logger = logging.getLogger(__name__)

try:  # pragma: no cover - exercised at runtime
    from langgraph.checkpoint.postgres import AsyncPostgresSaver
    from psycopg import AsyncConnection
except Exception:  # noqa: BLE001 - optional dependency
    AsyncPostgresSaver = None
    AsyncConnection = None


async def build_checkpointer() -> BaseCheckpointSaver:
    settings = get_settings()
    dsn = settings.langgraph_db_url
    if dsn and AsyncPostgresSaver is not None and AsyncConnection is not None:
        try:
            connection = await AsyncConnection.connect(dsn, autocommit=True)
            saver = AsyncPostgresSaver(connection)
            await saver.setup()
            logger.info("Durable LangGraph checkpointer enabled (PostgreSQL)")
            return saver
        except Exception as exc:  # noqa: BLE001 - degrade to in-memory
            logger.warning("PostgreSQL checkpointer unavailable: %s", exc)
    from langgraph.checkpoint.memory import InMemorySaver

    return InMemorySaver()