"""The Ask Kora AG-UI agent: the graph, its checkpointer, one instance per process.

The graph is compiled once (ASK-AGUI-02). The Postgres checkpointer needs an
async connection pool on the running event loop, so both are built on the
first request. Each request then runs on ``agent.clone()``, because the
adapter keeps the state of a run on the instance.
"""

import asyncio
from typing import Any

from ag_ui_langgraph import LangGraphAgent
from django.conf import settings

from apps.ai_core.chat import build_chat_model
from apps.assistant.graph import build_graph

AGENT_NAME = "ask_kora"

_agent: LangGraphAgent | None = None
_lock = asyncio.Lock()


def default_model() -> Any:
    return build_chat_model(temperature=0.2, timeout=60)


def _serde() -> Any:
    """Checkpoint serializer that may load the AG-UI models the adapter stores.

    The adapter keeps the run's context entries (``ag_ui`` ``Context``) in
    graph state. LangGraph warns on loading an unregistered type and will
    refuse it in a future version, so it is allowed by name.
    """

    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

    return JsonPlusSerializer(
        allowed_msgpack_modules=[("ag_ui._generated.models", "Context")]
    )


async def _postgres_checkpointer() -> Any:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg import sql
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    schema = settings.ASSISTANT_CHECKPOINT_SCHEMA
    url = settings.ASSISTANT_CHECKPOINT_DATABASE_URL
    pool = AsyncConnectionPool(
        url,
        min_size=1,
        max_size=4,
        open=False,
        kwargs={
            "autocommit": True,
            "prepare_threshold": None,
            "row_factory": dict_row,
            "options": f"-c search_path={schema}",
        },
    )
    await pool.open()
    async with pool.connection() as conn:
        await conn.execute(
            sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema))
        )
    checkpointer = AsyncPostgresSaver(pool, serde=_serde())  # type: ignore[arg-type]
    # Creates or migrates LangGraph's own tables in the schema. AK01 moves
    # this into a Django migration (RunPython) so deploys own it.
    await checkpointer.setup()
    return checkpointer


async def _checkpointer() -> Any:
    if settings.ASSISTANT_CHECKPOINTER == "memory":
        from langgraph.checkpoint.memory import InMemorySaver

        return InMemorySaver(serde=_serde())
    return await _postgres_checkpointer()


class AskKoraAgent(LangGraphAgent):
    """The AG-UI adapter, with state snapshots cut down to public state.

    The adapter always adds the raw LangChain messages (model metadata, token
    usage, full tool results) to every ``STATE_SNAPSHOT``, whatever the
    graph's output schema says. The client gets the conversation from
    ``MESSAGES_SNAPSHOT`` instead, so snapshots carry only ``PublicState``.
    """

    def get_state_snapshot(self, state: Any) -> Any:
        snapshot = super().get_state_snapshot(state)
        return {key: value for key, value in snapshot.items() if key != "messages"}


def make_agent(graph: Any) -> LangGraphAgent:
    return AskKoraAgent(
        name=AGENT_NAME,
        description="Ask Kora, the Kora CX assistant.",
        graph=graph,
        # Raw events would copy the whole graph state onto the wire.
        emit_raw_events=False,
    )


async def get_agent() -> LangGraphAgent:
    """The process-wide agent, built on first use."""

    global _agent
    if _agent is None:
        async with _lock:
            if _agent is None:
                graph = build_graph(default_model, checkpointer=await _checkpointer())
                _agent = make_agent(graph)
    return _agent


def set_agent_for_tests(agent: LangGraphAgent | None) -> None:
    global _agent
    _agent = agent
