"""What Ask Kora remembers about you (AK11). Logic: ``services/personal/memory.py``."""

from uuid import UUID

from ninja import Router

from apps.assistant.schemas import MemoryList, MemoryOut, MemoryPatchIn
from apps.assistant.services.personal.memory import (
    DeleteMemoryService,
    ListMemoriesService,
    UpdateMemoryService,
)
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["assistant"], auth=UniversalAuthBearer())


@router.get("/memories", response=MemoryList)
@require_permission(Permission.ASSISTANT_USE)
async def list_memories(request):
    """Your memories; nobody else sees them.

    Used by: web Ask Kora > Memory (/app/ask/memory); mobile Settings > Ask Kora.
    """

    return await ListMemoriesService(principal=request.auth).process()


@router.patch("/memories/{memory_id}", response=MemoryOut)
@require_permission(Permission.ASSISTANT_USE)
async def update_memory(request, memory_id: UUID, payload: MemoryPatchIn):
    """Change a memory's words, or keep it for another 180 days.

    Used by: web Ask Kora > Memory (/app/ask/memory); mobile Settings > Ask Kora.
    """

    return await UpdateMemoryService(
        principal=request.auth,
        memory_id=memory_id,
        text=payload.text,
        renew=payload.renew,
    ).process()


@router.delete("/memories/{memory_id}", response={204: None})
@require_permission(Permission.ASSISTANT_USE)
async def delete_memory(request, memory_id: UUID):
    """Forget one memory.

    Used by: web Ask Kora > Memory (/app/ask/memory); mobile Settings > Ask Kora.
    """

    await DeleteMemoryService(principal=request.auth, memory_id=memory_id).process()
    return 204, None
