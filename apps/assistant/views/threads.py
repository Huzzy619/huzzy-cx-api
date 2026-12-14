"""Ask Kora threads of the signed-in user: list, create, rename, pin,
archive, load history and stop a run (ASK-ARCH §5).

Each user sees only their own threads, whatever their role.
"""

from typing import TYPE_CHECKING
from uuid import UUID

from django.db.models import F
from django.utils import timezone
from ninja import Router

from apps.assistant import limits
from apps.assistant.models import AssistantThread
from apps.assistant.schemas import (
    StopOut,
    ThreadHistoryOut,
    ThreadIn,
    ThreadOut,
    ThreadPage,
    ThreadPatch,
)
from apps.common.exceptions import NotFoundError
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig

router = Router(tags=["assistant"], auth=UniversalAuthBearer())


def _mine(request, manager=AssistantThread.objects):
    return manager.filter(
        organisation_id=request.auth.organisation_id, user_id=request.auth.user_id
    )


async def _my_thread(request, thread_id: UUID, *, archived_too: bool = False):
    manager = AssistantThread.super_objects if archived_too else AssistantThread.objects
    thread = await _mine(request, manager).filter(id=thread_id).afirst()
    if thread is None:
        raise NotFoundError("Conversation not found.")
    return thread


@router.get("", response=ThreadPage)
@require_permission(Permission.ASSISTANT_USE)
async def list_threads(request, page: int = 1, page_size: int = 30):
    """Pinned first, then the most recent conversation."""

    page = max(page, 1)
    page_size = min(max(page_size, 1), 100)
    threads = _mine(request).order_by(
        "-pinned", F("last_message_at").desc(nulls_last=True), "-created_at"
    )
    start = (page - 1) * page_size
    return {
        "items": [thread async for thread in threads[start : start + page_size]],
        "count": await threads.acount(),
        "page": page,
        "page_size": page_size,
    }


@router.post("", response={201: ThreadOut})
@require_permission(Permission.ASSISTANT_USE)
async def create_thread(request, payload: ThreadIn):
    thread = await AssistantThread.objects.acreate(
        organisation_id=request.auth.organisation_id,
        user_id=request.auth.user_id,
        title=payload.title,
    )
    return 201, thread


@router.patch("/{thread_id}", response=ThreadOut)
@require_permission(Permission.ASSISTANT_USE)
async def update_thread(request, thread_id: UUID, payload: ThreadPatch):
    thread = await _my_thread(request, thread_id, archived_too=True)
    if payload.title is not None:
        thread.title = payload.title
    if payload.pinned is not None:
        thread.pinned = payload.pinned
    if payload.archived is not None:
        thread.archived_at = timezone.now() if payload.archived else None
    await thread.asave(update_fields=["title", "pinned", "archived_at", "updated_at"])
    return thread


@router.get("/{thread_id}/messages", response=ThreadHistoryOut)
@require_permission(Permission.ASSISTANT_USE)
async def thread_history(request, thread_id: UUID):
    """The thread from the checkpoint, for the client to seed its agent with."""

    thread = await _my_thread(request, thread_id, archived_too=True)
    # Imported here: these load LangChain, which the API must not load at
    # startup (apps/common/tests/test_startup_imports.py).
    from apps.assistant.agent import get_agent
    from apps.assistant.history import pending_interrupt, thread_messages

    agent = await get_agent()
    config: RunnableConfig = {"configurable": {"thread_id": str(thread.id)}}
    state = await agent.graph.aget_state(config)
    return {
        "messages": thread_messages(state.values or {}),
        "interrupt": pending_interrupt(state),
    }


@router.post("/{thread_id}/stop", response=StopOut)
@require_permission(Permission.ASSISTANT_USE)
async def stop_thread_run(request, thread_id: UUID):
    """Ask the thread's running answer to stop. The run ends within a second
    on whichever API process runs it."""

    thread = await _my_thread(request, thread_id, archived_too=True)
    await limits.request_stop(str(thread.id))
    return {"stopping": True}
