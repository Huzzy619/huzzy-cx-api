"""After each run: copy message text out of the checkpoint and title new threads.

The checkpoint stays the source of truth; ``AssistantMessage`` is a copy for
thread previews and search, upserted by message id so a re-run never
duplicates a row.
"""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from django.utils import timezone
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage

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
            rows.append(
                AssistantMessage(
                    thread=thread,
                    message_id=message.id,
                    role=role,
                    text=text,
                    context=context if role == AssistantMessage.Role.USER else None,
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
