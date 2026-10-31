"""LiveKit ``llm.LLM`` adapter that runs the LangGraph supervisor per turn.

The platform tools stay on the LiveKit side: the graph may decide to call one,
its ``AIMessage.tool_calls`` are surfaced as LiveKit ``ToolCall`` chunks, and
LiveKit executes them through the session function context. The tool result is
fed back on the next ``chat()`` round before the graph produces its answer.

Conversation memory is carried by LiveKit's message list, so each turn passes
the whole transcript to the graph with a stable thread id (the voice session
id) for durable checkpointing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from contextlib import suppress
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from livekit.agents import function_calling, llm

from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.tools import FunctionToolsBuilder
from voice_worker.graph.supervisor_graph import SupervisorAgentGraph

logger = logging.getLogger(__name__)


def _loads_arguments(raw) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}")
    except (json.JSONDecodeError, TypeError):
        return {}


def _tool_parameters(tool) -> dict[str, Any]:
    input_model = getattr(tool, "input_model", None) or getattr(
        tool, "parameters", None
    )
    if input_model is not None:
        schema = getattr(input_model, "model_json_schema", None)
        if callable(schema):
            return schema()
    return {"type": "object", "properties": {}}


def _inbound_tool_calls(message) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for call in getattr(message, "tool_calls", None) or []:
        results.append(
            {
                "name": getattr(call, "name", "") or "",
                "arguments": _loads_arguments(getattr(call, "arguments", {})),
                "id": getattr(call, "api_call_id", None) or uuid.uuid4().hex,
            }
        )
    return results


def _to_langchain_messages(messages: list[llm.ChatMessage]) -> list[Any]:
    converted: list[Any] = []
    for message in messages:
        role = getattr(message, "role", "") or ""
        content = getattr(message, "content", "") or ""
        tool_calls = _inbound_tool_calls(message)

        if role == "system":
            converted.append(SystemMessage(content=content))
            continue
        if role == "assistant":
            if content or tool_calls:
                converted.append(AIMessage(content=content, tool_calls=tool_calls))
            continue
        if role == "user":
            for call in tool_calls:
                tool_result = getattr(call, "output", None)
                if tool_result is not None:
                    converted.append(
                        ToolMessage(
                            content=str(tool_result), tool_call_id=call["id"]
                        )
                    )
            if content:
                converted.append(HumanMessage(content=content))
            continue
        if content:
            converted.append(HumanMessage(content=content))
    return converted


def _last_user_text(messages: list[llm.ChatMessage]) -> str:
    for message in reversed(messages):
        content = getattr(message, "content", "") or ""
        if content and getattr(message, "role", "") == "user":
            return content
    return ""


class LangGraphLLMAdapter(llm.LLM):
    """A LiveKit LLM whose turns are answered by the LangGraph supervisor."""

    def __init__(self, ctx: VoiceAgentContext) -> None:
        super().__init__()
        self._ctx = ctx
        self._tools = FunctionToolsBuilder(ctx).build()
        self._tool_definitions = [
            {
                "name": tool.name,
                "description": getattr(tool, "description", "") or tool.name,
                "parameters": _tool_parameters(tool),
            }
            for tool in self._tools
        ]
        self._graph = SupervisorAgentGraph(
            thread_id=ctx.voice_session_id,
            tool_definitions=self._tool_definitions,
        )

    def chat(
        self,
        messages: list[llm.ChatMessage],
        *,
        temperature: float | None = None,
        instructions: str | None = None,
        fnc_ctx: function_calling.FunctionContext | None = None,
        **kwargs: Any,
    ) -> llm.LLMStream:
        return _LangGraphStream(self, messages, fnc_ctx=fnc_ctx)

    async def _stream(
        self, messages: list[llm.ChatMessage], request_id: str
    ) -> Any:
        history = _to_langchain_messages(messages)
        agent_config = self._ctx.config.model_dump(mode="json")
        message = await self._graph.process_conversation(
            {
                "organisation_id": self._ctx.organisation_id,
                "voice_session_id": self._ctx.voice_session_id,
                "customer_id": self._ctx.interaction_id,
                "chat_id": self._ctx.voice_session_id,
                "current_user_message": _last_user_text(messages),
                "messages": history,
                "agent_config": agent_config,
                "tool_definitions": self._tool_definitions,
            }
        )

        tool_calls = getattr(message, "tool_calls", None) or []
        if tool_calls:
            yield _tool_call_chunk(request_id, tool_calls)
            return

        content = getattr(message, "content", "") or ""
        yield llm.ChatChunk(request_id=request_id, delta=content)


def _tool_call_chunk(
    request_id: str, tool_calls: list[dict[str, Any]]
) -> llm.ChatChunk:
    calls = [
        function_calling.ToolCall(
            api_call_id=call["id"],
            name=call["name"],
            arguments=json.dumps(call.get("arguments") or {}),
        )
        for call in tool_calls
    ]
    return llm.ChatChunk(request_id=request_id, tool_calls=calls)


class _LangGraphStream(llm.LLMStream):
    def __init__(
        self,
        adapter: LangGraphLLMAdapter,
        messages: list[llm.ChatMessage],
        *,
        fnc_ctx: function_calling.FunctionContext | None = None,
    ) -> None:
        super().__init__(adapter, messages=messages, fnc_ctx=fnc_ctx)
        self._adapter = adapter
        self._messages = messages
        self._request_id = uuid.uuid4().hex
        self._task: asyncio.Task | None = None
        self._chunks: list[llm.ChatChunk] = []
        self._index = 0
        self._consumed = False

    def __aiter__(self) -> _LangGraphStream:
        return self

    async def __anext__(self) -> llm.ChatChunk:
        if self._task is None:
            self._task = asyncio.create_task(self._run())
        if not self._consumed:
            await self._task
            self._consumed = True
        if self._index < len(self._chunks):
            chunk = self._chunks[self._index]
            self._index += 1
            return chunk
        raise StopAsyncIteration

    async def _run(self) -> None:
        try:
            async for chunk in self._adapter._stream(self._messages, self._request_id):
                self._chunks.append(chunk)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a live call must never hang
            logger.warning("LangGraph LLM stream failed: %s", exc)
            with suppress(BaseException):
                self._chunks.append(
                    llm.ChatChunk(
                        request_id=self._request_id,
                        delta="I'm sorry, I lost my train of thought. "
                        "Could you repeat that?",
                    )
                )


__all__ = ["LangGraphLLMAdapter"]