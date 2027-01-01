"""Answers saved to Reports from Ask Kora (AK09). Logic:
``services/personal/saved_answers.py``."""

from uuid import UUID

from ninja import Router

from apps.assistant.schemas import (
    SavedAnswerIn,
    SavedAnswerList,
    SavedAnswerOut,
    SavedAnswerRunOut,
)
from apps.assistant.services.personal.saved_answers import (
    DeleteSavedAnswerService,
    ListSavedAnswersService,
    OpenSavedAnswerService,
    SaveAnswerService,
)
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["assistant"], auth=UniversalAuthBearer())


@router.get("/saved-answers", response=SavedAnswerList)
@require_permission(Permission.ASSISTANT_USE)
async def list_saved_answers(request):
    """Saved answers you can open: yours and those shared with everyone.

    Used by: web Reports, saved answers; mobile Reports.
    """

    return await ListSavedAnswersService(principal=request.auth).process()


@router.post("/saved-answers", response={201: SavedAnswerOut})
@require_permission(Permission.ASSISTANT_USE)
async def save_answer(request, payload: SavedAnswerIn):
    """Save one of your answers that showed a table, chart or card.

    Used by: web and mobile Ask Kora, Save on an answer.
    """

    saved = await SaveAnswerService(
        principal=request.auth,
        message_id=payload.message_id,
        title=payload.title,
        visibility=payload.visibility,
    ).process()
    return 201, saved


@router.get("/saved-answers/{saved_id}", response=SavedAnswerRunOut)
@require_permission(Permission.ASSISTANT_USE)
async def open_saved_answer(request, saved_id: UUID):
    """Run the saved answer again with fresh data, as you.

    Used by: web Reports, saved answers; mobile Reports.
    """

    return await OpenSavedAnswerService(
        principal=request.auth, saved_id=saved_id
    ).process()


@router.delete("/saved-answers/{saved_id}", response={204: None})
@require_permission(Permission.ASSISTANT_USE)
async def delete_saved_answer(request, saved_id: UUID):
    """Delete a saved answer.

    Used by: web Reports, saved answers; mobile Reports.
    """

    await DeleteSavedAnswerService(principal=request.auth, saved_id=saved_id).process()
    return 204, None
