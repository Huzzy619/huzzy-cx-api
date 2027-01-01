"""Ask Kora's memory tools in a conversation (AK11).

``remember`` and ``list_memories`` are offered on every run that has a user,
whatever the question's route, because "remember that…" needs no data. The
graph runs them itself, like ``show``, so it can check consent against the
conversation: the user asked to remember in their latest message, or said
yes to Kora's confirm card in this turn.
"""

import json
import re
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, ToolMessage
from pydantic import BaseModel, Field

from apps.assistant.models import AssistantMemory
from apps.assistant.services.personal import memory
from apps.common.security import SecurityContext

REMEMBER_TOOL = "remember"
LIST_TOOL = "list_memories"
CONFIRM_TOOL = "confirm"
NAMES = {REMEMBER_TOOL, LIST_TOOL}

_ASKED = re.compile(r"\bremember\b", re.I)
_QUESTION = re.compile(r"\b(what|do|did)\s+(do\s+|did\s+)?you\s+remember\b", re.I)


class Ref(BaseModel):
    type: str = Field(description="team or queue")
    id: str


class RememberArgs(BaseModel):
    text: str = Field(
        min_length=3,
        max_length=300,
        description="What to remember, in the user's words, about the user.",
    )
    kind: AssistantMemory.Kind = Field(
        default=AssistantMemory.Kind.FACT,
        description="preference, fact, or alias (a name the user uses).",
    )
    refs: list[Ref] = Field(default_factory=list, max_length=5)


def schemas() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": REMEMBER_TOOL,
                "description": (
                    "Remember something about this user for later conversations. "
                    "Only after they asked you to, or said yes to your confirm."
                ),
                "parameters": RememberArgs.model_json_schema(),
            },
        },
        {
            "type": "function",
            "function": {
                "name": LIST_TOOL,
                "description": "List what you remember about this user.",
                "parameters": {"type": "object", "properties": {}},
            },
        },
    ]


def consented(turn: list[AnyMessage], question: str) -> bool:
    """The user asked to remember, or said yes to a confirm in this turn."""

    if _ASKED.search(question) and not _QUESTION.search(question):
        return True

    confirm_ids = {
        call["id"]
        for message in turn
        if isinstance(message, AIMessage)
        for call in message.tool_calls
        if call["name"] == CONFIRM_TOOL
    }
    for message in turn:
        if isinstance(message, ToolMessage) and message.tool_call_id in confirm_ids:
            try:
                if json.loads(str(message.content)).get("yes") is True:
                    return True
            except ValueError, AttributeError:
                continue

    return False


def untrusted(messages: list[AnyMessage]) -> list[str]:
    """Tool results in the conversation: data, never the user's own words."""

    return [
        str(message.content) for message in messages if isinstance(message, ToolMessage)
    ]


async def run(
    name: str,
    args: dict[str, Any],
    principal: SecurityContext,
    messages: list[AnyMessage],
    turn: list[AnyMessage],
    question: str,
) -> str:
    if name == LIST_TOOL:
        listed = await memory.ListMemoriesService(principal=principal).process()
        items = [
            {"text": item["text"], "kind": item["kind"]} for item in listed["items"]
        ]
        return json.dumps({"items": items}, default=str)

    try:
        parsed = RememberArgs.model_validate(args)
    except ValueError as error:
        return json.dumps({"saved": False, "reason": str(error)[:300]})

    result = await memory.remember(
        principal,
        text=parsed.text,
        kind=parsed.kind,
        refs=[ref.model_dump() for ref in parsed.refs],
        consented=consented(turn, question),
        untrusted=untrusted(messages),
    )

    return json.dumps(result, default=str)
