"""Which of the model's earlier reasoning to send back to it.

A Claude model signs the reasoning ("thinking") in its replies. The signature
covers the instructions, the tools and the messages it had read by then, and
newer models refuse a request in which any of those has changed since. Ask Kora
does change them: a question on a new topic adds tools, for example. The
reasoning from before the change is then left out. What Kora said, looked up and
found is always kept.
"""

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage

_THINKING = frozenset({"thinking", "redacted_thinking"})


def fingerprint(model_name: str, system: str, tools: list[dict[str, Any]]) -> str:
    """Changes whenever the start of the request does."""

    start = json.dumps([model_name, system, tools], sort_keys=True, default=str)
    return hashlib.sha256(start.encode()).hexdigest()


def note(
    noted: Mapping[str, Any] | None,
    start: str,
    messages: list[AnyMessage],
    *,
    pictures: bool,
) -> dict[str, Any]:
    """``{start, upto}``: reasoning up to the message ``upto`` can't be sent.

    A shared picture goes with one call only, so the messages differ next time:
    no reasoning is sent with one.
    """

    if noted and noted.get("start") == start and not pictures:
        return dict(noted)
    return {"start": start, "upto": messages[-1].id if messages else None}


def usable(messages: list[AnyMessage], upto: str | None) -> list[AnyMessage]:
    """The messages, without the reasoning in those up to ``upto``."""

    last = next((i for i, m in enumerate(messages) if upto and m.id == upto), -1)
    return [
        _without_thinking(message) if index <= last else message
        for index, message in enumerate(messages)
    ]


def _without_thinking(message: AnyMessage) -> AnyMessage:
    if not isinstance(message, AIMessage) or not isinstance(message.content, list):
        return message

    kept = [
        block
        for block in message.content
        if not (isinstance(block, dict) and block.get("type") in _THINKING)
    ]
    return message.model_copy(update={"content": kept})
