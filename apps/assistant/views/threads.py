"""Ask Kora threads of the signed-in user: list, create, rename, pin,
archive, delete, load history and stop a run. Logic: ``services/runs/threads.py``;
domain errors map to HTTP through the API's ``KoraError`` handler."""

from uuid import UUID

from ninja import Router

from apps.assistant.schemas import (
    StopOut,
    ThreadHistoryOut,
    ThreadIn,
    ThreadOut,
    ThreadPage,
    ThreadPatch,
)
from apps.assistant.services.runs.threads import (
    CreateThreadService,
    DeleteThreadService,
    ListThreadsService,
    StopThreadRunService,
    ThreadHistoryService,
    UpdateThreadService,
)
from apps.assistant.utils import thread_owner
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["assistant"], auth=UniversalAuthBearer())


@router.get("", response=ThreadPage)
@require_permission(Permission.ASSISTANT_USE)
async def list_threads(request, page: int = 1, page_size: int = 30, q: str = ""):
    """Pinned first, then the most recent conversation. ``q`` searches titles
    and messages.

    Used by: web Ask Kora (/app/ask) and the side panel; mobile Ask Kora.
    """

    return await ListThreadsService(
        **thread_owner(request), page=page, page_size=page_size, q=q
    ).process()


@router.post("", response={201: ThreadOut})
@require_permission(Permission.ASSISTANT_USE)
async def create_thread(request, payload: ThreadIn):
    """Create an empty Ask Kora conversation. The apps let the first message create it.

    Used by: no app calls it yet.
    """

    thread = await CreateThreadService(
        **thread_owner(request), title=payload.title
    ).process()
    return 201, thread


@router.patch("/{thread_id}", response=ThreadOut)
@require_permission(Permission.ASSISTANT_USE)
async def update_thread(request, thread_id: UUID, payload: ThreadPatch):
    """Rename, pin or archive a conversation.

    Used by: web Ask Kora, conversation list; mobile Ask Kora.
    """

    return await UpdateThreadService(
        **thread_owner(request),
        thread_id=thread_id,
        title=payload.title,
        pinned=payload.pinned,
        archived=payload.archived,
    ).process()


@router.delete("/{thread_id}", response={204: None})
@require_permission(Permission.ASSISTANT_USE)
async def delete_thread(request, thread_id: UUID):
    """Delete the conversation's content. It leaves the list for good.

    Used by: web Ask Kora, conversation list; mobile Ask Kora.
    """

    await DeleteThreadService(**thread_owner(request), thread_id=thread_id).process()
    return 204, None


@router.get("/{thread_id}/messages", response=ThreadHistoryOut)
@require_permission(Permission.ASSISTANT_USE)
async def thread_history(request, thread_id: UUID):
    """The thread from the checkpoint, for the client to seed its agent with.

    Used by: web Ask Kora and the side panel; mobile Ask Kora.
    """

    return await ThreadHistoryService(
        **thread_owner(request), thread_id=thread_id
    ).process()


@router.post("/{thread_id}/stop", response=StopOut)
@require_permission(Permission.ASSISTANT_USE)
async def stop_thread_run(request, thread_id: UUID):
    """Ask the thread's running answer to stop. The run ends within a second
    on whichever API process runs it.

    Used by: web Ask Kora, Stop button (through the web server).
    """

    return await StopThreadRunService(
        **thread_owner(request), thread_id=thread_id
    ).process()
