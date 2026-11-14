"""Campaign and callback routes."""

from __future__ import annotations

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
from apps.common.security import UniversalAuthBearer

router = Router(tags=["campaigns"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


@router.get("", response=list[CampaignRead])
@paginate(PageEnvelope)
async def list_campaigns(request, status: str | None = None):
    request.auth.require(Permission.CAMPAIGNS_READ)
    return await ListCampaignsService(
        organisation_id=request.auth.organisation_id, status=status
    ).process()


@router.post("", response={201: CampaignRead})
async def create_campaign(request, payload: CampaignCreate):
    request.auth.require(Permission.CAMPAIGNS_EDIT)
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
async def get_campaign(request, campaign_id: UUID):
    request.auth.require(Permission.CAMPAIGNS_READ)
    return await GetCampaignService(
        organisation_id=request.auth.organisation_id, campaign_id=campaign_id
    ).process()


@router.post("/{campaign_id}/audiences", response={201: AudienceRead})
async def import_audience(request, campaign_id: UUID, payload: AudienceImport):
    await GetCampaignService(
        organisation_id=request.auth.organisation_id, campaign_id=campaign_id
    ).process()
    request.auth.require(Permission.CAMPAIGNS_EDIT)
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
async def list_audiences(request, campaign_id: str):
    request.auth.require(Permission.CAMPAIGNS_READ)
    return await ListAudiencesService(
        organisation_id=request.auth.organisation_id, campaign_id=campaign_id
    ).process()


@router.get("/{campaign_id}/contacts", response=list[CampaignContactRead])
@paginate(PageEnvelope)
async def list_contacts(
    request, campaign_id: str, status: str | None = None, limit: int = 200
):
    request.auth.require(Permission.CAMPAIGNS_READ)
    return await ListContactsService(
        organisation_id=request.auth.organisation_id,
        campaign_id=campaign_id,
        status=status,
        limit=limit,
    ).process()


@router.get("/{campaign_id}/attempts", response=list[DialAttemptRead])
@paginate(PageEnvelope)
async def list_attempts(
    request, campaign_id: str, status: str | None = None, limit: int = 200
):
    request.auth.require(Permission.CAMPAIGNS_READ)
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
async def get_metrics(request, campaign_id: str):
    request.auth.require(Permission.CAMPAIGNS_READ)
    return await CampaignMetricsService(
        organisation_id=request.auth.organisation_id, campaign_id=campaign_id
    ).process()


@router.post("/{campaign_id}/approve", response=CampaignRead)
async def approve_campaign(request, campaign_id: UUID):
    request.auth.require(Permission.CAMPAIGNS_APPROVE)
    try:
        return await ApproveCampaignService(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/{campaign_id}/schedule", response=CampaignRead)
async def schedule_campaign(request, campaign_id: UUID, payload: ScheduleInput):
    request.auth.require(Permission.CAMPAIGNS_EDIT)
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
async def start_campaign(request, campaign_id: UUID):
    request.auth.require(Permission.CAMPAIGNS_RUN)
    try:
        return await StartCampaignService(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/{campaign_id}/pause", response=CampaignRead)
async def pause_campaign(request, campaign_id: UUID, payload: PauseInput):
    request.auth.require(Permission.CAMPAIGNS_RUN)
    try:
        return await PauseCampaignService(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            reason=payload.reason,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/{campaign_id}/resume", response=CampaignRead)
async def resume_campaign(request, campaign_id: UUID):
    request.auth.require(Permission.CAMPAIGNS_RUN)
    try:
        return await ResumeCampaignService(
            organisation_id=request.auth.organisation_id, campaign_id=campaign_id
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/{campaign_id}/complete", response=CampaignRead)
async def complete_campaign(request, campaign_id: UUID):
    request.auth.require(Permission.CAMPAIGNS_RUN)
    try:
        return await CompleteCampaignService(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/{campaign_id}/cancel", response=CampaignRead)
async def cancel_campaign(request, campaign_id: UUID):
    request.auth.require(Permission.CAMPAIGNS_EDIT)
    try:
        return await CancelCampaignService(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/opt-outs", response={201: dict})
async def register_opt_out(request, payload: OptOutInput):
    request.auth.require(Permission.SUPPRESSION_MAINTAIN)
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
async def list_suppressions(request, active: bool = True, limit: int = 200):
    request.auth.require(Permission.SUPPRESSION_MAINTAIN)
    return await ListSuppressionsService(
        organisation_id=request.auth.organisation_id, active=active, limit=limit
    ).process()


@router.post("/suppressions", response={201: dict})
async def add_suppression(request, payload: SuppressionInput):
    request.auth.require(Permission.SUPPRESSION_MAINTAIN)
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
async def lift_suppression(request, payload: SuppressionInput):
    request.auth.require(Permission.SUPPRESSION_MAINTAIN)
    removed = await LiftSuppressionService(
        organisation_id=request.auth.organisation_id,
        payload=payload,
        actor=request.auth,
    ).process()
    return {"removed": removed}


@router.get("/callbacks", response=list[CallbackRead])
@paginate(PageEnvelope)
async def list_callbacks(request, status: str | None = None, limit: int = 200):
    request.auth.require(Permission.CALLBACKS_READ)
    return await ListCallbacksService(
        organisation_id=request.auth.organisation_id, status=status, limit=limit
    ).process()


@router.post("/callbacks", response={201: CallbackRead})
async def create_callback(request, payload: CallbackCreate):
    request.auth.require(Permission.CALLBACKS_CREATE)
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
async def cancel_callback(request, callback_id: UUID, payload: CallbackCancel = None):
    request.auth.require(Permission.CALLBACKS_CREATE)
    try:
        return await CancelCallbackService(
            organisation_id=request.auth.organisation_id,
            callback_id=callback_id,
            reason=(payload.reason if payload else ""),
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
