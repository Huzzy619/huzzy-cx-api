"""A scripted chat model and helpers for running the Ask Kora graph in tests."""

import json
from typing import Any
from uuid import uuid4

from ag_ui.core import RunAgentInput, UserMessage
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGenerationChunk


class ScriptedModel(FakeMessagesListChatModel):
    """Returns the scripted replies in order and records what it was given."""

    calls: list[list[BaseMessage]] = []
    bound_tools: list[Any] = []

    def bind_tools(self, tools, **kwargs):  # noqa: ARG002
        self.bound_tools = list(tools)
        return self

    def _generate(self, messages, *args, **kwargs):
        self.calls.append(list(messages))
        return super()._generate(messages, *args, **kwargs)

    def _stream(self, messages, *args, **kwargs):
        """Stream the reply as one chunk, the way the adapter expects a model to."""

        reply = self._generate(messages, *args, **kwargs).generations[0].message
        chunk = AIMessageChunk(
            content=reply.content,
            id=reply.id,
            usage_metadata=getattr(reply, "usage_metadata", None),
            response_metadata=getattr(reply, "response_metadata", None) or {},
            tool_call_chunks=[
                {
                    "id": call["id"],
                    "name": call["name"],
                    "args": json.dumps(call["args"]),
                    "index": index,
                }
                for index, call in enumerate(getattr(reply, "tool_calls", []) or [])
            ],
        )
        yield ChatGenerationChunk(message=chunk)


def route_to(kind: str):
    """A router that always gives ``kind``, instead of asking the fast model."""

    async def router(messages):  # noqa: ARG001
        return kind

    return router


def scripted_graph(model: ScriptedModel, checkpointer: Any = None, **kwargs: Any):
    """The real graph with the scripted model at every tier and a fixed route."""

    from langgraph.checkpoint.memory import InMemorySaver

    from apps.assistant.graph import build_graph

    kwargs.setdefault("router", route_to("data"))
    return build_graph(
        lambda tier: model,  # noqa: ARG005
        checkpointer=checkpointer or InMemorySaver(),
        **kwargs,
    )


def costed(text: str, *, input_tokens: int, output_tokens: int) -> AIMessage:
    """A reply that reports token usage, as a real model does."""

    return AIMessage(
        content=text,
        usage_metadata={
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
        response_metadata={"model_name": "scripted-model"},
    )


def tool_call(name: str, args: dict[str, Any] | None = None) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {"id": f"call_{uuid4().hex[:8]}", "name": name, "args": args or {}}
        ],
    )


def run_input(
    text: str,
    *,
    thread_id: str = "thread-1",
    tools: list[dict[str, Any]] | None = None,
    context: list[dict[str, Any]] | None = None,
    forwarded_props: dict[str, Any] | None = None,
) -> RunAgentInput:
    return RunAgentInput(
        thread_id=thread_id,
        run_id=f"run-{uuid4().hex[:8]}",
        state={},
        messages=[UserMessage(id=f"msg-{uuid4().hex[:8]}", role="user", content=text)],
        tools=tools or [],
        context=context or [],
        forwarded_props=forwarded_props or {},
    )


async def collect(agent, run: RunAgentInput) -> list[Any]:
    return [event async for event in agent.run(run)]


def render_ui_operations(events: list[Any]) -> list[dict[str, Any]]:
    """The A2UI operations of every ``render_ui`` call in the events."""

    names = {
        event.tool_call_id: event.tool_call_name
        for event in events
        if event.type == "TOOL_CALL_START"
    }
    operations = []
    for event in events:
        if event.type != "TOOL_CALL_ARGS":
            continue
        if names.get(event.tool_call_id) == "render_ui":
            operations += json.loads(event.delta)["operations"]
    return operations
