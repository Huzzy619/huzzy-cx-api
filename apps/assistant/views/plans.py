"""Ask Kora plans of the signed-in user, and the organisation's Ask Kora
settings. Logic: ``services/changes/`` and ``plans/``."""

from uuid import UUID

from ninja import Router

from apps.actions.utils import decision_client
from apps.assistant.schemas import (
    AssistantSettingsOut,
    AssistantSettingsPatch,
    PlanOut,
    PlanPage,
    PlanRevisionIn,
    PlanStepPatch,
    PlanStepUpIn,
    PlanStepUpOut,
    SpokenDecisionIn,
    SpokenDecisionOut,
)
from apps.assistant.services.changes.plans import (
    ApprovePlanService,
    CancelPlanService,
    EditPlanStepService,
    GetPlanService,
    ListPlansService,
    PlanStepUpService,
    RefreshPlanService,
    RetryPlanService,
    SpokenDecisionService,
    UndoPlanService,
)
from apps.assistant.services.changes.writes import (
    GetAssistantSettingsService,
    UpdateAssistantSettingsService,
)
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["assistant"], auth=UniversalAuthBearer())


@router.get("/plans", response=PlanPage)
@require_permission(Permission.ASSISTANT_USE)
async def list_plans(request, status: str | None = None, thread_id: UUID | None = None):
    """Your plans, newest first ("My plans"), or one conversation's.

    Used by: web Ask Kora > My plans; mobile Ask Kora.
    """

    return await ListPlansService(
        principal=request.auth, status=status, thread_id=thread_id
    ).process()


@router.post("/plans/{plan_id}/spoken-decision", response=SpokenDecisionOut)
@require_permission(Permission.ASSISTANT_USE)
async def spoken_decision(request, plan_id: UUID, payload: SpokenDecisionIn):
    """What the user said after a plan was read aloud: approve, reject or
    other. A yes only counts for low-risk plans; the rest need a tap.

    Used by: web and mobile Ask Kora voice mode.
    """

    return await SpokenDecisionService(
        principal=request.auth,
        plan_id=plan_id,
        utterance=payload.utterance,
        revision=payload.revision,
        frame_attached=payload.frame_attached,
    ).process()


@router.get("/plans/{plan_id}", response=PlanOut)
@require_permission(Permission.ASSISTANT_USE)
async def get_plan(request, plan_id: UUID):
    """One plan with its steps and their previews.

    Used by: web and mobile Ask Kora, plan card.
    """

    return await GetPlanService(principal=request.auth, plan_id=plan_id).process()


@router.patch("/plans/{plan_id}/steps/{index}", response=PlanOut)
@require_permission(Permission.ASSISTANT_USE)
async def edit_plan_step(request, plan_id: UUID, index: int, payload: PlanStepPatch):
    """Change a step's editable fields, or include or leave it out. The step
    is previewed again and the plan's revision goes up.

    Used by: web and mobile Ask Kora, plan card.
    """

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
    """Preview every step again and give the plan another 30 minutes.

    Used by: web and mobile Ask Kora, plan card.
    """

    return await RefreshPlanService(
        principal=request.auth, plan_id=plan_id, revision=payload.revision
    ).process()


@router.post("/plans/{plan_id}/cancel", response=PlanOut)
@require_permission(Permission.ASSISTANT_USE)
async def cancel_plan(request, plan_id: UUID):
    """Stop a plan: steps that haven't started are cancelled.

    Used by: web and mobile Ask Kora, plan card.
    """

    return await CancelPlanService(principal=request.auth, plan_id=plan_id).process()


@router.post("/plans/{plan_id}/approve", response=PlanOut)
@require_permission(Permission.ASSISTANT_USE)
async def approve_plan(request, plan_id: UUID, payload: PlanRevisionIn):
    """Approve an undo or retry plan. Plans proposed in a conversation are
    approved there.

    Used by: web and mobile Ask Kora, plan card.
    """

    return await ApprovePlanService(
        principal=request.auth, plan_id=plan_id, revision=payload.revision
    ).process()


@router.post("/plans/{plan_id}/undo", response=PlanOut)
@require_permission(Permission.ASSISTANT_USE)
async def undo_plan(request, plan_id: UUID):
    """Draft a plan that reverses this plan's changes, for you to approve.

    Used by: web and mobile Ask Kora, plan card.
    """

    return await UndoPlanService(principal=request.auth, plan_id=plan_id).process()


@router.post("/plans/{plan_id}/retry", response=PlanOut)
@require_permission(Permission.ASSISTANT_USE)
async def retry_plan(request, plan_id: UUID):
    """Draft a plan that runs this plan's failed steps again.

    Used by: web and mobile Ask Kora, plan card.
    """

    return await RetryPlanService(principal=request.auth, plan_id=plan_id).process()


@router.post("/plans/{plan_id}/step-up", response=PlanStepUpOut)
@require_permission(Permission.ASSISTANT_USE)
async def plan_step_up(request, plan_id: UUID, payload: PlanStepUpIn):
    """Confirm it's you before approving a plan with a high-risk step: your
    password on the web, the step-up token from the phone app.

    Used by: web and mobile Ask Kora, plan card.
    """

    return await PlanStepUpService(
        client=decision_client(request), plan_id=plan_id, password=payload.password
    ).process()


@router.get("/settings", response=AssistantSettingsOut)
@require_permission(Permission.ASSISTANT_USE)
async def get_settings(request):
    """Whether Ask Kora may make changes, and for which roles.

    Used by: web Settings > Organisation and Ask Kora; mobile Ask Kora.
    """

    return await GetAssistantSettingsService(
        organisation_id=request.auth.organisation_id
    ).process()


@router.patch("/settings", response=AssistantSettingsOut)
@require_permission(Permission.ASSISTANT_USE)
async def update_settings(request, payload: AssistantSettingsPatch):
    """Turn Ask Kora's changes on or off, and pick the roles that may use them.
    Owners and admins only.

    Used by: web Settings > Organisation.
    """

    return await UpdateAssistantSettingsService(
        principal=request.auth,
        writes_enabled=payload.writes_enabled,
        write_roles=payload.write_roles,
        voice_enabled=payload.voice_enabled,
        force_own_speech=payload.force_own_speech,
        allow_sharing=payload.allow_sharing,
        confirm_shared_with_plan=payload.confirm_shared_with_plan,
    ).process()
