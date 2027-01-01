"""After each run: copy message text out of the checkpoint and title new threads.

The checkpoint stays the source of truth; ``AssistantMessage`` is a copy for
thread previews and search, upserted by message id so a re-run never
duplicates a row.
"""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from django.utils import timezone
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from apps.ai_core.usage import ai_job
from apps.assistant.llm import ModelTier, default_model
from apps.assistant.models import AssistantMessage, AssistantThread
from apps.assistant.repositories.assistant import assistant_message_repository

logger = logging.getLogger(__name__)

TITLE_LENGTH = 60

Titler = Callable[[str], Awaitable[str]]


def _text(message: AnyMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content

    return " ".join(
        part.get("text", "") for part in content if isinstance(part, dict)
    ).strip()


def _fallback_title(question: str) -> str:
    title = " ".join(question.split())
    return title if len(title) <= TITLE_LENGTH else title[: TITLE_LENGTH - 1] + "…"


@ai_job("ask_kora_title")
async def model_title(question: str) -> str:
    """A short title from the fast model; the question itself if that fails."""

    try:
        reply = await default_model(ModelTier.FAST).ainvoke(
            [
                SystemMessage(
                    content=(
                        "Write a title of at most six words for a conversation "
                        "that starts with the user's message. No quotes, no "
                        "full stop."
                    )
                ),
                HumanMessage(content=question[:1000]),
            ]
        )

        title = _text(reply).strip().strip('"')
        return _fallback_title(title or question)
    except Exception:
        logger.warning("Ask Kora could not title a thread", exc_info=True)
        return _fallback_title(question)


def answer_extras(values: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The surfaces and lookups of each turn, by the id of the turn's last
    answer: what the user saw with it (ASK-UI-07, ASK-UX-30)."""

    surfaces_after: dict[str, list[Any]] = {}
    recipes_after: dict[str, list[Any]] = {}
    for surface in values.get("surfaces") or []:
        operations = surface["message"]["content"]["operations"]
        surfaces_after.setdefault(surface["after_tool_call"], []).append(operations)
        recipes_after.setdefault(surface["after_tool_call"], []).extend(
            surface.get("recipe") or []
        )

    provenance = values.get("provenance") or {}

    extras: dict[str, dict[str, Any]] = {}
    question: str | None = None
    shown: list[Any] = []
    recipe: list[Any] = []
    answer: str | None = None

    def close() -> None:
        if answer is not None:
            extras[answer] = {
                "a2ui": shown or None,
                "provenance": provenance.get(question or "") or None,
                "recipe": recipe or None,
            }

    for message in values.get("messages") or []:
        if isinstance(message, HumanMessage):
            close()
            question, shown, recipe, answer = message.id, [], [], None
        elif isinstance(message, ToolMessage):
            shown += surfaces_after.get(message.tool_call_id, [])
            recipe += recipes_after.get(message.tool_call_id, [])
        elif isinstance(message, AIMessage) and _text(message) and message.id:
            answer = message.id

    close()
    return extras


async def project_thread(
    thread: AssistantThread,
    values: dict[str, Any],
    *,
    titler: Titler | None = None,
) -> None:
    """Upsert the text of user and assistant messages, then title the thread
    on its first answer."""

    rows = []
    contexts = values.get("contexts") or {}
    extras = answer_extras(values)
    for message in values.get("messages") or []:
        if isinstance(message, HumanMessage):
            role = AssistantMessage.Role.USER
        elif isinstance(message, AIMessage):
            role = AssistantMessage.Role.ASSISTANT
        else:
            continue

        text = _text(message)
        if text and message.id:
            context = contexts.get(message.id, {}).get("context")
            extra = extras.get(message.id, {})
            rows.append(
                AssistantMessage(
                    thread=thread,
                    message_id=message.id,
                    role=role,
                    text=text,
                    context=context if role == AssistantMessage.Role.USER else None,
                    a2ui=extra.get("a2ui"),
                    provenance=extra.get("provenance"),
                    recipe=extra.get("recipe"),
                )
            )

    await assistant_message_repository.upsert_texts(rows)

    fields = ["last_message_at", "updated_at"]
    thread.last_message_at = timezone.now()
    first_question = next(
        (row.text for row in rows if row.role == AssistantMessage.Role.USER), ""
    )
    if not thread.title and first_question:
        thread.title = await (titler or model_title)(first_question)
        fields.append("title")

    await thread.asave(update_fields=fields)
