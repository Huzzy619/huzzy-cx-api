"""Ask Kora working a screen (AK21). Logic: ``services/changes/screen_actions.py``."""

from ninja import Router

from apps.assistant.schemas import (
    ScreenActionIn,
    ScreenActionOut,
    ScreenDecisionIn,
    ScreenDecisionOut,
)
from apps.assistant.services.changes.screen_actions import (
    RecordScreenActionService,
    ScreenDecisionService,
)
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["assistant"], auth=UniversalAuthBearer(allow_api_keys=False))


@router.post("/decision", response=ScreenDecisionOut)
@require_permission(Permission.ASSISTANT_USE)
async def screen_decision(request, payload: ScreenDecisionIn):
    """What the user said to "Save these changes?": approve, reject or other.
    Fails closed: unsure is other.

    Used by: web and mobile Ask Kora, while Kora fills in a screen.
    """

    return await ScreenDecisionService(
        utterance=payload.utterance,
        summary=payload.summary,
        frame_attached=payload.frame_attached,
    ).process()


@router.post("", response=ScreenActionOut)
@require_permission(Permission.ASSISTANT_USE)
async def record_screen_action(request, payload: ScreenActionIn):
    """Audit a save, undo, decline or handover Kora made on a screen.

    Used by: web and mobile Ask Kora, while Kora fills in a screen.
    """

    return await RecordScreenActionService(
        principal=request.auth,
        kind=payload.kind,
        target=payload.target,
        tier=payload.tier,
        outcome=payload.outcome,
        page=payload.page,
    ).process()
