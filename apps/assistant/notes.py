"""What was true when each message was sent: the time, the page, the controls on
the screen and what Kora remembers.

Models charge far less for a conversation that only grows, and some refuse one
whose earlier part changed. So these facts are not in the system prompt: each is
written once, kept with the message it came with, and put above that message's
text every time the model reads the conversation.
"""

import json
from collections.abc import Mapping
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage

from apps.assistant import prompts

PAGE_CONTEXT_DESCRIPTION = "kora.page_context"
SCREEN_DESCRIPTION = "kora.screen"
# What the client sends is cut to this many characters.
PAGE_CONTEXT_LIMIT = 4000
SCREEN_LIMIT = 12000


def context_entry(state: Mapping[str, Any], wanted: str) -> str | None:
    """A context entry the client published, as text."""

    for entry in state.get("ag-ui", {}).get("context", []) or []:
        # The adapter passes AG-UI ``Context`` models; a resumed state has dicts.
        if isinstance(entry, dict):
            description, value = entry.get("description"), entry.get("value")
        else:
            description = getattr(entry, "description", None)
            value = getattr(entry, "value", None)

        if description == wanted:
            return value if isinstance(value, str) else json.dumps(value)

    return None


def note_key(messages: list[AnyMessage]) -> str | None:
    """The id to keep a note under: the last message, when the model will read
    it (a question, or the app's answer to a call the model made)."""

    last = messages[-1] if messages else None
    if isinstance(last, HumanMessage):
        return last.id

    if isinstance(last, ToolMessage):
        called = {
            call["id"]
            for message in messages
            if isinstance(message, AIMessage)
            for call in message.tool_calls
        }
        return last.tool_call_id if last.tool_call_id in called else None

    return None


def write(
    state: Mapping[str, Any],
    *,
    page: str,
    screen: str,
    memories: str = "",
    moved: str = "",
    timezone: str = "",
) -> dict[str, Any]:
    """The state update that adds a note to the last message. It has only what
    changed since the last note the model can still see."""

    key = note_key(state.get("messages") or [])
    if key is None:
        return {}

    noted = state.get("noted") or {}
    changed = {
        name: value
        for name, value in (("page", page), ("screen", screen))
        if value != noted.get(name, "")
    }

    if memories and memories != noted.get("memories"):
        changed["memories"] = memories

    shown = dict(changed)
    if moved and "page" in shown:
        shown["page"] = f"{page}\n{moved}".strip()

    text = prompts.message_note(timezone=timezone, **shown)
    if not text:
        return {}

    return {"notes": {key: text}, "noted": {**noted, **changed}}


def with_notes(
    messages: list[AnyMessage], notes: Mapping[str, str]
) -> list[AnyMessage]:
    """The conversation with each note above its message's text (copies: the
    stored messages stay as the user wrote them)."""

    out: list[AnyMessage] = []
    for message in messages:
        key = (
            message.tool_call_id if isinstance(message, ToolMessage) else message.id
        ) or ""
        note = notes.get(key)
        if not note:
            out.append(message)
            continue

        content: Any

        if isinstance(message.content, str):
            content = f"{note}\n\n{message.content}"
        else:
            content = [{"type": "text", "text": note}, *message.content]

        out.append(message.model_copy(update={"content": content}))

    return out
