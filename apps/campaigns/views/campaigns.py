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
from apps.campaigns.services.audience import columns as audience_columns
from apps.campaigns.services.audience import csv_import as audience_import
from apps.campaigns.services.audience import single_contact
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
from apps.campaigns.services.overview import insights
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
    """The organisation's outbound campaigns.

    Used by: web Overview; the campaigns page uses ``/campaigns/board``; also the
    public API, with an API key.
    """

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
    """STUDIO-60: one server page of the campaign table with progress columns.

    Used by: web Campaigns (/app/designer/campaigns); mobile Campaigns.
    """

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
    """The columns the audience importer accepts (labels, required, hints).

    Used by: web campaign page > Audience.
    """

    return audience_columns.columns_body()


@router.get("/audience-template.csv")
@require_permission(Permission.CAMPAIGNS_READ)
async def get_audience_template_csv(request):
    """A CSV with the importer's headings and one example row it skips.

    Used by: web campaign page > Audience.
    """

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
    """Create a draft campaign.

    Used by: web New campaign (/app/designer/campaigns/new).
    """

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
    """Record that someone asked not to be called.

    Used by: no app screen yet.
    """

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
    """Numbers that must not be called.

    Used by: no app screen yet.
    """

    return await ListSuppressionsService(
        organisation_id=request.auth.organisation_id, active=active, limit=limit
    ).process()


@router.post("/suppressions", response={201: dict})
@require_permission(Permission.SUPPRESSION_MAINTAIN)
async def add_suppression(request, payload: SuppressionInput):
    """Stop campaigns calling a number.

    Used by: no app screen yet.
    """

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
    """Allow a blocked number to be called again.

    Used by: no app screen yet.
    """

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
    """Callbacks customers asked for.

    Used by: the public API, with an API key. No app screen yet.
    """

    return await ListCallbacksService(
        organisation_id=request.auth.organisation_id, status=status, limit=limit
    ).process()


@router.post("/callbacks", response={201: CallbackRead})
@require_permission(Permission.CALLBACKS_CREATE)
async def create_callback(request, payload: CallbackCreate):
    """Book a callback at a time the customer chose.

    Used by: the public API, with an API key. No app screen yet.
    """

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
    """Cancel a booked callback.

    Used by: the public API, with an API key. No app screen yet.
    """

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
    """One campaign: its setup, status and limits.

    Used by: web campaign page (/app/designer/campaigns/[id]); mobile campaign page;
    also the public API, with an API key.
    """

    return await GetCampaignService(
        organisation_id=request.auth.organisation_id, campaign_id=campaign_id
    ).process()


@router.patch("/{campaign_id}/orchestration", response=CampaignRead)
@require_permission(Permission.CAMPAIGNS_EDIT)
async def patch_campaign_orchestration(
    request, campaign_id: UUID, payload: CampaignOrchestrationPatch
):
    """Optional workflow bind. Agent-only campaigns remain valid forever.

    Used by: web campaign page > Setup.
    """

    from apps.workflows.services.binding.binds import patch_campaign_workflow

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
    """Add contacts to a campaign from JSON.

    The console uploads a file through ``/audience/imports`` instead.

    Used by: no app calls it now.
    """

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
    """The contact lists added to a campaign.

    Used by: web campaign page > Audience; also the public API, with an API key.
    """

    return await ListAudiencesService(
        organisation_id=request.auth.organisation_id, campaign_id=campaign_id
    ).process()


@router.get("/{campaign_id}/contacts", response=list[CampaignContactRead])
@paginate(PageEnvelope)
@require_permission(Permission.CAMPAIGNS_READ)
async def list_contacts(
    request, campaign_id: UUID, status: str | None = None, limit: int = 200
):
    """The people on a campaign, by status.

    Used by: web campaign page > Audience and Results; also the public API, with an
    API key.
    """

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
    """Add one contact without a CSV, with the importer's validation.

    Used by: web campaign page > Audience, Add contact.
    """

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
    """Remove a contact that has not been called yet.

    Used by: web campaign page > Audience.
    """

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
    """The calls a campaign has made.

    Used by: web campaign page > Results; also the public API, with an API key.
    """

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
    """Counts of a campaign's contacts and calls by status.

    The console shows the funnel instead.

    Used by: the public API, with an API key. No app screen.
    """

    return await CampaignMetricsService(
        organisation_id=request.auth.organisation_id, campaign_id=campaign_id
    ).process()


@router.get("/{campaign_id}/preview", response=CampaignPreviewRead)
@require_permission(Permission.CAMPAIGNS_READ)
async def preview_campaign(request, campaign_id: UUID):
    """What would happen if the campaign ran now: who can be called, who is blocked and
    why.

    Used by: web campaign page > Review & schedule; also the public API, with an API
    key.
    """

    return await CampaignPreviewService(
        organisation_id=request.auth.organisation_id, campaign_id=campaign_id
    ).process()


@router.post("/{campaign_id}/approve", response=CampaignRead)
@require_permission(Permission.CAMPAIGNS_APPROVE)
async def approve_campaign(request, campaign_id: UUID):
    """Approve a campaign, which it needs before it can start.

    Used by: web campaign page > Review & schedule, Approve.
    """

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
    """Choose when the campaign runs.

    Used by: web campaign page > Review & schedule, Save schedule.
    """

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
    """Start calling.

    Used by: web campaign page, Start; also the public API, with an API key.
    """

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
    """Stop placing new calls until the campaign is resumed.

    Used by: web campaign page, Pause; mobile campaign page; also the public API,
    with an API key.
    """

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
    """Carry on calling after a pause.

    Used by: web campaign page, Resume; mobile campaign page; also the public API,
    with an API key.
    """

    try:
        return await ResumeCampaignService(
            organisation_id=request.auth.organisation_id, campaign_id=campaign_id
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/{campaign_id}/complete", response=CampaignRead)
@require_permission(Permission.CAMPAIGNS_RUN)
async def complete_campaign(request, campaign_id: UUID):
    """Finish a campaign early and keep its results.

    Used by: the public API, with an API key. No app screen.
    """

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
    """Cancel a campaign for good.

    Used by: web campaign page, Cancel.
    """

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
    file: File[UploadedFile],
    mapping: Form[str],
    default_time_zone: Form[str] = "",
):
    """Upload a contact file and check it: which rows are valid, repeated, missing
    consent or blocked. No one is added until the import is committed.

    Used by: web campaign page > Audience, Import.
    """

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
    """One upload and its check results.

    Used by: no app calls it yet; the upload already returns them.
    """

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
    """Add the valid rows of a checked file to the campaign, once the person confirms
    consent.

    Used by: web campaign page > Audience, Import.
    """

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
    """A CSV of the rows that were rejected, with the reason for each.

    Used by: web campaign page > Audience, Download rejected rows.
    """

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
    """What the campaign is likely to cost.

    Used by: web campaign page and its Start dialog; also the public API, with an
    API key.
    """

    try:
        return await insights.campaign_estimate(
            organisation_id=request.auth.organisation_id, campaign_id=campaign_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.patch("/{campaign_id}/limits", response=CampaignRead)
@require_permission(Permission.CAMPAIGNS_EDIT)
async def patch_limits(request, campaign_id: UUID, payload: LimitsInput):
    """Change calling hours, pace and retry limits.

    Refused once the campaign is running or finished.

    Used by: web campaign page (/app/designer/campaigns/[id]), limits form.
    """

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
    """How far contacts got: dialled, reached, completed and resolved.

    Used by: web campaign page > Results; also the public API, with an API key.
    """

    try:
        return await insights.campaign_funnel(
            organisation_id=request.auth.organisation_id, campaign_id=campaign_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.get("/{campaign_id}/contacts/{contact_id}", response=dict)
@require_permission(Permission.CAMPAIGNS_READ)
async def get_contact_detail(request, campaign_id: UUID, contact_id: UUID):
    """One contact with every call made to them.

    Used by: web campaign page > Results, contact panel; also the public API, with
    an API key.
    """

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
    """Call one number with the campaign's agent, to hear it before starting.

    Used by: web campaign page, Test call to yourself.
    """

    try:
        return await insights.place_test_call(
            organisation_id=request.auth.organisation_id,
            campaign_id=campaign_id,
            phone_number=payload.phone_number,
            actor=request.auth,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
