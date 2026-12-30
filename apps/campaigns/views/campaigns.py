"""Campaign and callback routes."""

import json
from uuid import UUID

from django.http import HttpResponse
from ninja import File, Form, Router
from ninja.errors import HttpError
from ninja.files import UploadedFile
from ninja.pagination import paginate

from apps.campaigns.cache import campaign_board_cache, campaigns_cache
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
    ContactAddInput,
    DialAttemptRead,
    ImportCommitInput,
    LimitsInput,
    OptOutInput,
    PauseInput,
    ScheduleInput,
    SuppressionInput,
    SuppressionRead,
    TestCallInput,
)
from apps.campaigns.services import (
    audience_columns,
    audience_import,
    insights,
    single_contact,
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
from apps.common.exceptions import KoraError, ValidationError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["campaigns"], auth=UniversalAuthBearer())


@router.get("", response=list[CampaignRead])
@paginate(PageEnvelope)
@require_permission(Permission.CAMPAIGNS_READ)
async def list_campaigns(request, status: str | None = None):
    org_id = request.auth.organisation_id
    return await campaigns_cache.aget_or_build(
        lambda: ListCampaignsService(organisation_id=org_id, status=status).process(),
        {"status": status},
        scope_id=org_id,
    )


@router.get("/board", response=dict)
@require_permission(Permission.CAMPAIGNS_READ)
async def campaign_board(
    request, page: int = 1, page_size: int = 25, q: str = "", status: str = ""
):
    """STUDIO-60: one server page of the campaign table with progress columns."""
    org_id = request.auth.organisation_id
    return await campaign_board_cache.aget_or_build(
        lambda: insights.campaign_board(
            org_id, page=page, page_size=page_size, q=q, status=status
        ),
        {"page": page, "page_size": page_size, "q": q, "status": status},
        scope_id=org_id,
    )


@router.get("/audience-template", response=dict)
@require_permission(Permission.CAMPAIGNS_READ)
async def get_audience_template(request):
    """The columns the audience importer accepts (labels, required, hints)."""
    return audience_columns.columns_body()


@router.get("/audience-template.csv")
@require_permission(Permission.CAMPAIGNS_READ)
async def get_audience_template_csv(request):
    """A CSV with the importer's headings and one example row it skips."""
    response = HttpResponse(
        audience_columns.template_csv(), content_type="text/csv; charset=utf-8"
    )
    response["Content-Disposition"] = (
        f'attachment; filename="{audience_columns.TEMPLATE_FILE_NAME}"'
    )
    return response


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
        raise kora_http(exc) from exc
    return 201, campaign


# Fixed paths come before "/{campaign_id}", which would otherwise match them.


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
        raise kora_http(exc) from exc
    return 201, {
        "phone_number": preference.phone_number,
        "allow_calls": preference.allow_calls,
    }


@router.get("/suppressions", response=list[SuppressionRead])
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
        raise kora_http(exc) from exc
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
        raise kora_http(exc) from exc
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
        raise kora_http(exc) from exc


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
        raise kora_http(exc) from exc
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
        raise kora_http(exc) from exc
    return 201, audience


@router.get("/{campaign_id}/audiences", response=list[AudienceRead])
@paginate(PageEnvelope)
@require_permission(Permission.CAMPAIGNS_READ)
async def list_audiences(request, campaign_id: UUID):
    return await ListAudiencesService(
        organisation_id=request.auth.organisation_id, campaign_id=campaign_id
    ).process()


@router.get("/{campaign_id}/contacts", response=list[CampaignContactRead])
@paginate(PageEnvelope)
@require_permission(Permission.CAMPAIGNS_READ)
async def list_contacts(
    request, campaign_id: UUID, status: str | None = None, limit: int = 200
):
    return await ListContactsService(
        organisation_id=request.auth.organisation_id,
        campaign_id=campaign_id,
        status=status,
        limit=limit,
    ).process()


@router.post(
    "/{campaign_id}/contacts",
    response={201: CampaignContactRead, 400: dict, 404: dict, 409: dict},
)
@require_permission(Permission.CAMPAIGNS_EDIT)
async def add_contact(request, campaign_id: UUID, payload: ContactAddInput):
    """Add one contact without a CSV, with the importer's validation."""
    try:
        contact = await single_contact.add_contact(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            phone_number=payload.phone_number,
            name=payload.name,
            consent_ref=payload.consent_ref,
            consent_at=payload.consent_at,
            time_zone=payload.time_zone,
            consent_attested=payload.consent_attested,
            actor=request.auth,
        )
    except KoraError as exc:
        # The form shows the message under the field it names.
        return exc.http_status, {
            "detail": exc.message,
            "code": exc.code,
            "field": exc.context.get("field", ""),
        }
    return 201, contact


@router.delete("/{campaign_id}/contacts/{contact_id}", response={204: None})
@require_permission(Permission.CAMPAIGNS_EDIT)
async def delete_contact(request, campaign_id: UUID, contact_id: UUID):
    """Remove a contact that has not been called yet."""
    try:
        await single_contact.remove_contact(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            contact_id=contact_id,
            actor=request.auth,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return 204, None


@router.get("/{campaign_id}/attempts", response=list[DialAttemptRead])
@paginate(PageEnvelope)
@require_permission(Permission.CAMPAIGNS_READ)
async def list_attempts(
    request, campaign_id: UUID, status: str | None = None, limit: int = 200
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
async def get_metrics(request, campaign_id: UUID):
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
        raise kora_http(exc) from exc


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
        raise kora_http(exc) from exc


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
        raise kora_http(exc) from exc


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
        raise kora_http(exc) from exc


@router.post("/{campaign_id}/resume", response=CampaignRead)
@require_permission(Permission.CAMPAIGNS_RUN)
async def resume_campaign(request, campaign_id: UUID):
    try:
        return await ResumeCampaignService(
            organisation_id=request.auth.organisation_id, campaign_id=campaign_id
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc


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
        raise kora_http(exc) from exc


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
        raise kora_http(exc) from exc


# ---------------------------------------------------------------------------
# S32: audience import, estimate, limits, funnel, contact drawer, test call
# ---------------------------------------------------------------------------


@router.post("/{campaign_id}/audience/imports", response={201: dict})
@require_permission(Permission.CAMPAIGNS_EDIT)
async def post_audience_import(
    request,
    campaign_id: UUID,
    file: UploadedFile = File(...),  # noqa: B008 - ninja's multipart marker
    mapping: str = Form(...),
    default_time_zone: str = Form(""),
):
    try:
        try:
            parsed = json.loads(mapping or "{}")
        except ValueError as exc:
            raise ValidationError("Column mapping must be JSON.") from exc
        if not isinstance(parsed, dict):
            raise ValidationError("Column mapping must be an object.")
        if (file.size or 0) > audience_import.MAX_BYTES:
            raise ValidationError("The file is larger than 5 MB.")
        row = await audience_import.validate_import(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            content=file.read(),
            file_name=file.name or "",
            mapping=parsed,
            default_time_zone=default_time_zone,
            actor=request.auth,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return 201, audience_import.import_body(row)


@router.get("/{campaign_id}/audience/imports/{import_id}", response=dict)
@require_permission(Permission.CAMPAIGNS_READ)
async def get_audience_import(request, campaign_id: UUID, import_id: UUID):
    try:
        row = await audience_import.load_import(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            import_id=import_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return audience_import.import_body(row)


@router.post("/{campaign_id}/audience/imports/{import_id}/commit", response=dict)
@require_permission(Permission.CAMPAIGNS_EDIT)
async def commit_audience_import(
    request, campaign_id: UUID, import_id: UUID, payload: ImportCommitInput
):
    try:
        row = await audience_import.commit_import(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            import_id=import_id,
            name=payload.name,
            consent_attested=payload.consent_attested,
            actor=request.auth,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return audience_import.import_body(row)


@router.get("/{campaign_id}/audience/imports/{import_id}/errors.csv")
@require_permission(Permission.CAMPAIGNS_READ)
async def get_audience_import_errors(request, campaign_id: UUID, import_id: UUID):
    try:
        row = await audience_import.load_import(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            import_id=import_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    if not row.error_csv:
        raise HttpError(404, "No rejected rows, or the error file has expired.")
    response = HttpResponse(row.error_csv, content_type="text/csv; charset=utf-8")
    base = (row.file_name or "audience").rsplit(".", 1)[0][:80]
    response["Content-Disposition"] = f'attachment; filename="{base}-errors.csv"'
    return response


@router.get("/{campaign_id}/estimate", response=dict)
@require_permission(Permission.CAMPAIGNS_READ)
async def get_estimate(request, campaign_id: UUID):
    try:
        return await insights.campaign_estimate(
            organisation_id=request.auth.organisation_id, campaign_id=campaign_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.patch("/{campaign_id}/limits", response=CampaignRead)
@require_permission(Permission.CAMPAIGNS_EDIT)
async def patch_limits(request, campaign_id: UUID, payload: LimitsInput):
    try:
        await insights.update_limits(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            data=payload.dict(),
            actor=request.auth,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return await GetCampaignService(
        organisation_id=request.auth.organisation_id, campaign_id=campaign_id
    ).process()


@router.get("/{campaign_id}/funnel", response=dict)
@require_permission(Permission.CAMPAIGNS_READ)
async def get_funnel(request, campaign_id: UUID):
    try:
        return await insights.campaign_funnel(
            organisation_id=request.auth.organisation_id, campaign_id=campaign_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.get("/{campaign_id}/contacts/{contact_id}", response=dict)
@require_permission(Permission.CAMPAIGNS_READ)
async def get_contact_detail(request, campaign_id: UUID, contact_id: UUID):
    try:
        return await insights.contact_detail(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            contact_id=contact_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/{campaign_id}/test-call", response=dict)
@require_permission(Permission.CAMPAIGNS_EDIT)
async def post_test_call(request, campaign_id: UUID, payload: TestCallInput):
    try:
        return await insights.place_test_call(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            phone_number=payload.phone_number,
            actor=request.auth,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
