"""Campaign and callback routes."""

from uuid import UUID

from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.campaigns.schemas import (
    AudienceImport,
    AudienceRead,
    CallbackCancel,
    CallbackCreate,
    CallbackRead,
    CampaignContactRead,
    CampaignCreate,
    CampaignMetricRead,
    CampaignOrchestrationPatch,
    CampaignPreviewRead,
    CampaignRead,
    DialAttemptRead,
    OptOutInput,
    PauseInput,
    ScheduleInput,
    SuppressionInput,
)
from apps.campaigns.services.board import (
    AddSuppressionService,
    ApproveCampaignService,
    CampaignMetricsService,
    CampaignPreviewService,
    CancelCallbackService,
    CancelCampaignService,
    CompleteCampaignService,
    CreateCallbackService,
    CreateCampaignService,
    GetCampaignService,
    ImportAudienceService,
    LiftSuppressionService,
    ListAttemptsService,
    ListAudiencesService,
    ListCallbacksService,
    ListCampaignsService,
    ListContactsService,
    ListSuppressionsService,
    PauseCampaignService,
    RegisterOptOutService,
    ResumeCampaignService,
    ScheduleCampaignService,
    StartCampaignService,
)
from apps.common.exceptions import KoraError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["campaigns"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


@router.get("", response=list[CampaignRead])
@paginate(PageEnvelope)
@require_permission(Permission.CAMPAIGNS_READ)
async def list_campaigns(request, status: str | None = None):
    return await ListCampaignsService(
        organisation_id=request.auth.organisation_id, status=status
    ).process()


@router.post("", response={201: CampaignRead})
@require_permission(Permission.CAMPAIGNS_EDIT)
async def create_campaign(request, payload: CampaignCreate):
    try:
        campaign = await CreateCampaignService(
            organisation_id=request.auth.organisation_id,
            payload=payload,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, campaign


@router.get("/{campaign_id}", response=CampaignRead)
@require_permission(Permission.CAMPAIGNS_READ)
async def get_campaign(request, campaign_id: UUID):
    return await GetCampaignService(
        organisation_id=request.auth.organisation_id, campaign_id=campaign_id
    ).process()


@router.patch("/{campaign_id}/orchestration", response=CampaignRead)
@require_permission(Permission.CAMPAIGNS_EDIT)
async def patch_campaign_orchestration(
    request, campaign_id: UUID, payload: CampaignOrchestrationPatch
):
    """Optional workflow bind. Agent-only campaigns remain valid forever."""
    from apps.workflows.services.binds import patch_campaign_workflow

    try:
        await patch_campaign_workflow(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            workflow_definition_id=payload.workflow_definition_id,
            clear_workflow=payload.clear_workflow,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return await GetCampaignService(
        organisation_id=request.auth.organisation_id, campaign_id=campaign_id
    ).process()


@router.post("/{campaign_id}/audiences", response={201: AudienceRead})
@require_permission(Permission.CAMPAIGNS_EDIT)
async def import_audience(request, campaign_id: UUID, payload: AudienceImport):
    try:
        audience = await ImportAudienceService(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            payload=payload,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, audience


@router.get("/{campaign_id}/audiences", response=list[AudienceRead])
@paginate(PageEnvelope)
@require_permission(Permission.CAMPAIGNS_READ)
async def list_audiences(request, campaign_id: str):
    return await ListAudiencesService(
        organisation_id=request.auth.organisation_id, campaign_id=campaign_id
    ).process()


@router.get("/{campaign_id}/contacts", response=list[CampaignContactRead])
@paginate(PageEnvelope)
@require_permission(Permission.CAMPAIGNS_READ)
async def list_contacts(
    request, campaign_id: str, status: str | None = None, limit: int = 200
):
    return await ListContactsService(
        organisation_id=request.auth.organisation_id,
        campaign_id=campaign_id,
        status=status,
        limit=limit,
    ).process()


@router.get("/{campaign_id}/attempts", response=list[DialAttemptRead])
@paginate(PageEnvelope)
@require_permission(Permission.CAMPAIGNS_READ)
async def list_attempts(
    request, campaign_id: str, status: str | None = None, limit: int = 200
):
    return await ListAttemptsService(
        organisation_id=request.auth.organisation_id,
        campaign_id=campaign_id,
        status=status,
        limit=limit,
    ).process()


@router.get(
    "/{campaign_id}/metrics",
    response=list[CampaignMetricRead],
    summary="campaign metrics",
)
@paginate(PageEnvelope)
@require_permission(Permission.CAMPAIGNS_READ)
async def get_metrics(request, campaign_id: str):
    return await CampaignMetricsService(
        organisation_id=request.auth.organisation_id, campaign_id=campaign_id
    ).process()


@router.get("/{campaign_id}/preview", response=CampaignPreviewRead)
@require_permission(Permission.CAMPAIGNS_READ)
async def preview_campaign(request, campaign_id: UUID):
    return await CampaignPreviewService(
        organisation_id=request.auth.organisation_id, campaign_id=campaign_id
    ).process()


@router.post("/{campaign_id}/approve", response=CampaignRead)
@require_permission(Permission.CAMPAIGNS_APPROVE)
async def approve_campaign(request, campaign_id: UUID):
    try:
        return await ApproveCampaignService(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/{campaign_id}/schedule", response=CampaignRead)
@require_permission(Permission.CAMPAIGNS_EDIT)
async def schedule_campaign(request, campaign_id: UUID, payload: ScheduleInput):
    try:
        return await ScheduleCampaignService(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            payload=payload,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/{campaign_id}/start", response=CampaignRead)
@require_permission(Permission.CAMPAIGNS_RUN)
async def start_campaign(request, campaign_id: UUID):
    try:
        return await StartCampaignService(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/{campaign_id}/pause", response=CampaignRead)
@require_permission(Permission.CAMPAIGNS_RUN)
async def pause_campaign(request, campaign_id: UUID, payload: PauseInput):
    try:
        return await PauseCampaignService(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            reason=payload.reason,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/{campaign_id}/resume", response=CampaignRead)
@require_permission(Permission.CAMPAIGNS_RUN)
async def resume_campaign(request, campaign_id: UUID):
    try:
        return await ResumeCampaignService(
            organisation_id=request.auth.organisation_id, campaign_id=campaign_id
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/{campaign_id}/complete", response=CampaignRead)
@require_permission(Permission.CAMPAIGNS_RUN)
async def complete_campaign(request, campaign_id: UUID):
    try:
        return await CompleteCampaignService(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/{campaign_id}/cancel", response=CampaignRead)
@require_permission(Permission.CAMPAIGNS_EDIT)
async def cancel_campaign(request, campaign_id: UUID):
    try:
        return await CancelCampaignService(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/opt-outs", response={201: dict})
@require_permission(Permission.SUPPRESSION_MAINTAIN)
async def register_opt_out(request, payload: OptOutInput):
    try:
        preference = await RegisterOptOutService(
            organisation_id=request.auth.organisation_id,
            payload=payload,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, {
        "phone_number": preference.phone_number,
        "allow_calls": preference.allow_calls,
    }


@router.get("/suppressions", response=list[dict])
@paginate(PageEnvelope)
@require_permission(Permission.SUPPRESSION_MAINTAIN)
async def list_suppressions(request, active: bool = True, limit: int = 200):
    return await ListSuppressionsService(
        organisation_id=request.auth.organisation_id, active=active, limit=limit
    ).process()


@router.post("/suppressions", response={201: dict})
@require_permission(Permission.SUPPRESSION_MAINTAIN)
async def add_suppression(request, payload: SuppressionInput):
    try:
        entry = await AddSuppressionService(
            organisation_id=request.auth.organisation_id,
            payload=payload,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, {"id": str(entry.id), "phone_number": entry.phone_number}


@router.post("/suppressions/lift", response={200: dict})
@require_permission(Permission.SUPPRESSION_MAINTAIN)
async def lift_suppression(request, payload: SuppressionInput):
    removed = await LiftSuppressionService(
        organisation_id=request.auth.organisation_id,
        payload=payload,
        actor=request.auth,
    ).process()
    return {"removed": removed}


@router.get("/callbacks", response=list[CallbackRead])
@paginate(PageEnvelope)
@require_permission(Permission.CALLBACKS_READ)
async def list_callbacks(request, status: str | None = None, limit: int = 200):
    return await ListCallbacksService(
        organisation_id=request.auth.organisation_id, status=status, limit=limit
    ).process()


@router.post("/callbacks", response={201: CallbackRead})
@require_permission(Permission.CALLBACKS_CREATE)
async def create_callback(request, payload: CallbackCreate):
    try:
        callback = await CreateCallbackService(
            organisation_id=request.auth.organisation_id,
            payload=payload,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, callback


@router.post("/callbacks/{callback_id}/cancel", response=CallbackRead)
@require_permission(Permission.CALLBACKS_CREATE)
async def cancel_callback(
    request, callback_id: UUID, payload: CallbackCancel | None = None
):
    try:
        return await CancelCallbackService(
            organisation_id=request.auth.organisation_id,
            callback_id=callback_id,
            reason=(payload.reason if payload else ""),
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
