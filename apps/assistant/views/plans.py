"""Ask Kora plans of the signed-in user, and the organisation's Ask Kora
settings. Logic: ``services/plans.py``, ``plans/``, ``services/writes.py``."""

from uuid import UUID

from ninja import Router

from apps.assistant.schemas import (
    AssistantSettingsOut,
    AssistantSettingsPatch,
    PlanOut,
    PlanPage,
    PlanRevisionIn,
    PlanStepPatch,
)
from apps.assistant.services.plans import (
    CancelPlanService,
    EditPlanStepService,
    GetPlanService,
    ListPlansService,
    RefreshPlanService,
)
from apps.assistant.services.writes import (
    GetAssistantSettingsService,
    UpdateAssistantSettingsService,
)
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["assistant"], auth=UniversalAuthBearer())


@router.get("/plans", response=PlanPage)
@require_permission(Permission.ASSISTANT_USE)
async def list_plans(request, status: str | None = None, thread_id: UUID | None = None):
    """Your plans, newest first ("My plans"), or one conversation's."""

    return await ListPlansService(
        principal=request.auth, status=status, thread_id=thread_id
    ).process()


@router.get("/plans/{plan_id}", response=PlanOut)
@require_permission(Permission.ASSISTANT_USE)
async def get_plan(request, plan_id: UUID):
    return await GetPlanService(principal=request.auth, plan_id=plan_id).process()


@router.patch("/plans/{plan_id}/steps/{index}", response=PlanOut)
@require_permission(Permission.ASSISTANT_USE)
async def edit_plan_step(request, plan_id: UUID, index: int, payload: PlanStepPatch):
    """Change a step's editable fields, or include or leave it out. The step
    is previewed again and the plan's revision goes up."""

    return await EditPlanStepService(
        principal=request.auth,
        plan_id=plan_id,
        index=index,
        revision=payload.revision,
        included=payload.included,
        changes=payload.changes,
    ).process()


@router.post("/plans/{plan_id}/refresh", response=PlanOut)
@require_permission(Permission.ASSISTANT_USE)
async def refresh_plan(request, plan_id: UUID, payload: PlanRevisionIn):
    """Preview every step again and give the plan another 30 minutes."""

    return await RefreshPlanService(
        principal=request.auth, plan_id=plan_id, revision=payload.revision
    ).process()


@router.post("/plans/{plan_id}/cancel", response=PlanOut)
@require_permission(Permission.ASSISTANT_USE)
async def cancel_plan(request, plan_id: UUID):
    """Stop a plan: steps that haven't started are cancelled."""

    return await CancelPlanService(principal=request.auth, plan_id=plan_id).process()


@router.get("/settings", response=AssistantSettingsOut)
@require_permission(Permission.ASSISTANT_USE)
async def get_settings(request):
    return await GetAssistantSettingsService(
        organisation_id=request.auth.organisation_id
    ).process()


@router.patch("/settings", response=AssistantSettingsOut)
@require_permission(Permission.ASSISTANT_USE)
async def update_settings(request, payload: AssistantSettingsPatch):
    """Turn Ask Kora's changes on or off, and pick the roles that may use them.
    Owners and admins only."""

    return await UpdateAssistantSettingsService(
        principal=request.auth,
        writes_enabled=payload.writes_enabled,
        write_roles=payload.write_roles,
    ).process()
