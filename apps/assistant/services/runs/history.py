"""A thread's history for the client, rebuilt from the checkpoint (ASK-AGUI-42).

The runtime's in-memory runner forgets threads on restart and isn't shared
between web instances, so clients load history from here and seed the agent
with it (``agent.setMessages``). The messages mirror the checkpoint exactly,
in the AG-UI format the adapter streams, so the next run continues the same
thread without duplicates. Surfaces are not LangChain messages; the graph
records them in state and they are put back after the tool result that
produced them.
"""

from typing import Any

from ag_ui_langgraph.utils import langchain_messages_to_agui


def thread_messages(values: dict[str, Any]) -> list[dict[str, Any]]:
    """AG-UI messages (JSON, camelCase) for the checkpoint ``values``."""

    surfaces_after: dict[str, list[dict[str, Any]]] = {}
    for surface in values.get("surfaces") or []:
        surfaces_after.setdefault(surface["after_tool_call"], []).append(
            surface["message"]
        )

    messages: list[dict[str, Any]] = []
    for message in langchain_messages_to_agui(values.get("messages") or []):
        data = message.model_dump(by_alias=True, exclude_none=True)
        messages.append(data)

        if data.get("role") == "tool":
            messages.extend(surfaces_after.pop(data.get("toolCallId", ""), []))

    return messages


def pending_interrupt(state: Any) -> Any:
    """The value of an interrupt the thread is waiting on (a plan to approve),
    or ``None``."""

    for task in getattr(state, "tasks", ()) or ():
        for item in getattr(task, "interrupts", ()) or ():
            return item.value
    return None


def provenance_by_question(values: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """The lookups behind each answer, by the user message it answered."""

    return values.get("provenance") or {}


def context_labels(values: dict[str, Any]) -> dict[str, str]:
    """The page each user message was sent from, by message id, for the
    "Now looking at" lines (ASK-UX-11)."""

    return {
        message_id: entry.get("label", "")
        for message_id, entry in (values.get("contexts") or {}).items()
    }
