"""The signed-in user's Ask Kora threads (ASK-ARCH §5).

Each user sees only their own threads, whatever their role.
"""

from typing import Any
from uuid import UUID

from django.utils import timezone

from apps.assistant.models import AssistantThread
from apps.assistant.repositories.assistant import (
    assistant_message_repository,
    assistant_thread_repository,
)
from apps.assistant.services.runs import limits
from apps.common.base_service import BaseService
from apps.common.exceptions import NotFoundError

MAX_PAGE_SIZE = 100


async def owned_thread(
    *, organisation_id, user_id, thread_id: UUID, archived_too: bool = False
) -> AssistantThread:
    thread = await assistant_thread_repository.owned(
        organisation_id=organisation_id,
        user_id=user_id,
        thread_id=thread_id,
        archived_too=archived_too,
    )
    if thread is None:
        raise NotFoundError("Conversation not found.")

    return thread


class ListThreadsService(BaseService):
    def __init__(
        self, *, organisation_id, user_id, page: int, page_size: int, q: str = ""
    ):
        self.organisation_id = organisation_id
        self.user_id = user_id
        self.page = max(page, 1)
        self.page_size = min(max(page_size, 1), MAX_PAGE_SIZE)
        self.q = " ".join(q.split())[:100]

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        if self.q:
            # Search: titles and message text, the user's own threads only (AK11).
            threads = assistant_thread_repository.search(
                organisation_id=self.organisation_id, user_id=self.user_id, q=self.q
            )
        else:
            threads = assistant_thread_repository.for_user(
                organisation_id=self.organisation_id, user_id=self.user_id
            )

        start = (self.page - 1) * self.page_size
        return {
            "items": [t async for t in threads[start : start + self.page_size]],
            "count": await threads.acount(),
            "page": self.page,
            "page_size": self.page_size,
        }


class CreateThreadService(BaseService):
    def __init__(self, *, organisation_id, user_id, title: str):
        self.organisation_id = organisation_id
        self.user_id = user_id
        self.title = title

    async def process(self, *args: Any, **kwargs: Any) -> AssistantThread:
        return await assistant_thread_repository.acreate(
            organisation_id=self.organisation_id,
            user_id=self.user_id,
            title=self.title,
        )


class UpdateThreadService(BaseService):
    """Rename, pin or archive (``None`` leaves a field as it is)."""

    def __init__(
        self,
        *,
        organisation_id,
        user_id,
        thread_id: UUID,
        title: str | None = None,
        pinned: bool | None = None,
        archived: bool | None = None,
    ):
        self.owner = {"organisation_id": organisation_id, "user_id": user_id}
        self.thread_id = thread_id
        self.title = title
        self.pinned = pinned
        self.archived = archived

    async def process(self, *args: Any, **kwargs: Any) -> AssistantThread:
        thread = await owned_thread(
            **self.owner, thread_id=self.thread_id, archived_too=True
        )

        if self.title is not None:
            thread.title = self.title
        if self.pinned is not None:
            thread.pinned = self.pinned
        if self.archived is not None:
            thread.archived_at = timezone.now() if self.archived else None

        await thread.asave(
            update_fields=["title", "pinned", "archived_at", "updated_at"]
        )
        return thread


class ThreadHistoryService(BaseService):
    """The thread from the agent's checkpoint, for the client to seed its
    agent with, plus the interrupt it waits on (a plan to approve)."""

    def __init__(self, *, organisation_id, user_id, thread_id: UUID):
        self.owner = {"organisation_id": organisation_id, "user_id": user_id}
        self.thread_id = thread_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        thread = await owned_thread(
            **self.owner, thread_id=self.thread_id, archived_too=True
        )

        # Imported here: these load LangChain, which the API must not load at
        # startup (apps/common/tests/test_startup_imports.py).
        from apps.assistant.agent import get_agent
        from apps.assistant.services.runs.history import (
            context_labels,
            pending_interrupt,
            provenance_by_question,
            thread_messages,
        )

        agent = await get_agent()
        state = await agent.graph.aget_state(
            {"configurable": {"thread_id": str(thread.id)}}
        )

        return {
            "messages": thread_messages(state.values or {}),
            "interrupt": pending_interrupt(state),
            "contexts": context_labels(state.values or {}),
            "provenance": provenance_by_question(state.values or {}),
        }


class StopThreadRunService(BaseService):
    """Ask the thread's running answer to stop. The run ends within a second
    on whichever API process runs it."""

    def __init__(self, *, organisation_id, user_id, thread_id: UUID):
        self.owner = {"organisation_id": organisation_id, "user_id": user_id}
        self.thread_id = thread_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        thread = await owned_thread(
            **self.owner, thread_id=self.thread_id, archived_too=True
        )
        await limits.request_stop(str(thread.id))
        return {"stopping": True}


class DeleteThreadService(BaseService):
    """Delete a conversation's content: its checkpoint and message text.

    The thread row stays, archived and untitled, because its runs hold the
    usage the organisation's daily credit cap counts; deleting them would
    reset the cap.
    """

    def __init__(self, *, organisation_id, user_id, thread_id: UUID):
        self.owner = {"organisation_id": organisation_id, "user_id": user_id}
        self.thread_id = thread_id

    async def process(self, *args: Any, **kwargs: Any) -> None:
        thread = await owned_thread(
            **self.owner, thread_id=self.thread_id, archived_too=True
        )

        from langgraph.checkpoint.base import BaseCheckpointSaver

        from apps.assistant.agent import get_agent

        agent = await get_agent()
        checkpointer = agent.graph.checkpointer
        if isinstance(checkpointer, BaseCheckpointSaver):
            await checkpointer.adelete_thread(str(thread.id))

        await assistant_message_repository.for_thread(thread).adelete()
        thread.title = ""
        thread.pinned = False
        thread.archived_at = timezone.now()
        await thread.asave(
            update_fields=["title", "pinned", "archived_at", "updated_at"]
        )
