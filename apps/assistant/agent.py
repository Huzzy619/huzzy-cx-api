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

from apps.assistant.checkpoint import conninfo
from apps.assistant.graph import build_graph
from apps.assistant.llm import default_model
from apps.assistant.plans import set_aside

AGENT_NAME = "ask_kora"

_agent: LangGraphAgent | None = None
_lock = asyncio.Lock()
# How many times this process compiled the graph; tests check it stays at one.
graphs_built = 0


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
    """The checkpointer over a small pool of its own (tables: migration 0002)."""

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    params = conninfo()
    pool = AsyncConnectionPool(
        min_size=1,
        max_size=4,
        open=False,
        kwargs={
            **params,
            "autocommit": True,
            "prepare_threshold": None,
            "row_factory": dict_row,
        },
    )

    await pool.open()

    return AsyncPostgresSaver(pool, serde=_serde())  # type: ignore[arg-type]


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

    async def prepare_stream(self, input: Any, agent_state: Any, config: Any) -> Any:
        """A new question while a plan waits sets the plan aside first
        (plans/set_aside.py); otherwise the adapter only repeats the pause."""

        command = (input.forwarded_props or {}).get("command") or {}
        resuming = bool(input.resume) or (
            isinstance(command, dict) and command.get("resume") is not None
        )
        checkpoint = agent_state.values.get("messages", [])
        config.setdefault("configurable", {})["thread_id"] = input.thread_id
        if (
            not resuming
            and set_aside.waiting_plan_id(agent_state)
            and set_aside.asks_something_new(input.messages or [], checkpoint)
            and await set_aside.set_aside_waiting_plan(self.graph, config, agent_state)
        ):
            agent_state = await self.graph.aget_state(config)

        return await super().prepare_stream(input, agent_state, config)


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

    global _agent, graphs_built

    if _agent is None:
        async with _lock:
            if _agent is None:
                graph = build_graph(default_model, checkpointer=await _checkpointer())
                graphs_built += 1
                _agent = make_agent(graph)

    return _agent


def set_agent_for_tests(agent: LangGraphAgent | None) -> None:
    global _agent
    _agent = agent
