"""Supervisor graph: intent classification, RAG delegation, and answer.

Each voice turn invokes the graph with the caller's transcript and a stable
thread id equal to the voice session id. The compiled graph is cached per
process and backed by a durable checkpointer when configured.
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from voice_worker.graph.checkpointer import build_checkpointer
from voice_worker.graph.nodes.answer import (
    generate_final_answer,
    route_after_stage_prompt,
)
from voice_worker.graph.nodes.classify_intent import classify_intent
from voice_worker.graph.nodes.rag import call_rag_graph
from voice_worker.graph.nodes.summarize import summarization_node
from voice_worker.graph.state import (
    MessageIntent,
    ParentGraphNodes,
    ParentGraphState,
)

logger = logging.getLogger(__name__)


class SupervisorAgentGraph:
    def __init__(
        self,
        *,
        thread_id: str,
        tool_definitions: list[dict[Any, Any]] | None = None,
    ) -> None:
        self._thread_id = thread_id
        self._tool_definitions = tool_definitions or []
        self._graph = None
        self._checkpointer = None

    def _build_supervisor_graph(self):
        graph = StateGraph(ParentGraphState)
        graph.add_node(ParentGraphNodes.SUMMARIZE.value, summarization_node)
        graph.add_node(ParentGraphNodes.RAG_AGENT.value, call_rag_graph)
        graph.add_node(ParentGraphNodes.CLASSIFY_INTENT.value, classify_intent)
        graph.add_node(
            ParentGraphNodes.GENERATE_FINAL_ANSWER.value, generate_final_answer
        )

        graph.add_edge(START, ParentGraphNodes.CLASSIFY_INTENT.value)
        graph.add_edge(START, ParentGraphNodes.SUMMARIZE.value)
        graph.add_conditional_edges(
            ParentGraphNodes.CLASSIFY_INTENT.value,
            route_after_stage_prompt,
            {
                MessageIntent.KNOWLEDGE_BASE_INQUIRY.value: (
                    ParentGraphNodes.RAG_AGENT.value
                ),
                MessageIntent.GENERAL_CHAT.value: (
                    ParentGraphNodes.GENERATE_FINAL_ANSWER.value
                ),
            },
        )
        graph.add_edge(
            ParentGraphNodes.RAG_AGENT.value,
            ParentGraphNodes.GENERATE_FINAL_ANSWER.value,
        )
        graph.add_edge(ParentGraphNodes.GENERATE_FINAL_ANSWER.value, END)
        return graph

    async def _get_graph(self):
        if self._graph is None:
            self._checkpointer = await build_checkpointer()
            self._graph = self._build_supervisor_graph().compile(
                checkpointer=self._checkpointer
            )
        return self._graph

    def _config(self) -> RunnableConfig:
        return {
            "configurable": {
                "thread_id": self._thread_id,
            }
        }

    async def process_conversation(
        self,
        initial_state: ParentGraphState,
        *,
        include_tool_definitions: bool = True,
    ) -> Any:
        graph = await self._get_graph()
        state = dict(initial_state)
        if include_tool_definitions:
            state["tool_definitions"] = self._tool_definitions
        result = await graph.ainvoke(state, self._config())
        return result["messages"][-1]

    async def process_conversation_text(
        self,
        *,
        user_message: str,
        chat_id: str,
        customer_id: str,
        organisation_id: str,
        voice_session_id: str | None = None,
        agent_config: dict | None = None,
    ) -> str:
        message = await self.process_conversation(
            {
                "customer_id": customer_id,
                "chat_id": chat_id,
                "organisation_id": organisation_id,
                "voice_session_id": voice_session_id,
                "current_user_message": user_message,
                "messages": [{"role": "user", "content": user_message}],
                "agent_config": agent_config or {},
            }
        )
        return message.content