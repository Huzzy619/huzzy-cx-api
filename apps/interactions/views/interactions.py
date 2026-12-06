"""Interaction routes."""

from uuid import UUID

from django.utils import timezone
from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.interactions.models import InteractionEvent
from apps.interactions.schemas import (
    DispositionInput,
    InteractionRead,
    InteractionSummaryRead,
    InteractionToolOut,
    QualityAckInput,
    QualityEvaluationOut,
    QualityNoteInput,
    QualityRetryOut,
    RecordingPlaybackRead,
    RecordingRead,
    RejectAssignmentInput,
    TimelineOut,
    TranscriptRead,
    TransferInput,
)
from apps.interactions.services import quality
from apps.interactions.services.access import (
    AcceptAssignmentService,
    GetInteractionService,
    GetInteractionSummaryService,
    GetRecordingPlaybackService,
    ListInteractionsService,
    ListInteractionToolsService,
    ListRecordingsService,
    ListTranscriptsService,
    RejectAssignmentService,
    ReviewSummaryService,
    SubmitDispositionService,
    TransferInteractionService,
)

router = Router(tags=["interactions"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


def _can_read_interaction(principal) -> bool:
    return principal.has_permission(
        Permission.INTERACTIONS_READ_QUEUE
    ) or principal.has_permission(Permission.INTERACTIONS_READ_ASSIGNED)


@router.get("/quality", response=list[QualityEvaluationOut])
@paginate(PageEnvelope)
@require_permission(Permission.INTERACTIONS_READ)
async def list_quality(
    request, status: str | None = None, interaction_id: UUID | None = None
):
    """Reviewers see all evaluations; others see the ones they handled."""
    return await quality.list_evaluations(
        principal=request.auth, status=status, interaction_id=interaction_id
    )


@router.get("/quality/{evaluation_id}", response=QualityEvaluationOut)
@require_permission(Permission.INTERACTIONS_READ)
async def get_quality(request, evaluation_id: UUID):
    return await quality.get_evaluation(
        principal=request.auth, evaluation_id=evaluation_id
    )


@router.post("/quality/{evaluation_id}/notes", response=QualityEvaluationOut)
@require_permission(Permission.INTERACTIONS_READ)
async def add_quality_note(request, evaluation_id: UUID, payload: QualityNoteInput):
    return await quality.add_note(
        principal=request.auth, evaluation_id=evaluation_id, body=payload.body
    )


@router.post("/quality/{evaluation_id}/ack", response=QualityEvaluationOut)
@require_permission(Permission.INTERACTIONS_READ)
async def acknowledge_quality(request, evaluation_id: UUID, payload: QualityAckInput):
    return await quality.acknowledge(
        principal=request.auth,
        evaluation_id=evaluation_id,
        decision=payload.decision,
        note=payload.note,
    )


@router.post("/quality/{evaluation_id}/retry", response={202: QualityRetryOut})
@require_permission(Permission.INTERACTIONS_READ)
async def retry_quality(request, evaluation_id: UUID):
    return 202, await quality.retry(principal=request.auth, evaluation_id=evaluation_id)


@router.get("", response=list[InteractionRead])
@paginate(PageEnvelope)
@require_permission(Permission.INTERACTIONS_READ)
async def list_interactions(
    request,
    status: str | None = None,
    customer_id: UUID | None = None,
    view: str | None = None,
    q: str | None = None,
    channel: str | None = None,
):
    """`view`: all (default), mine (assigned to the caller), escalated, simulations.
    `q` searches the customer's name, reference or exact phone."""
    return await ListInteractionsService(
        request.auth.organisation_id,
        status,
        customer_id,
        view=view,
        membership_id=request.auth.membership_id,
        q=q,
        channel=channel,
    ).process()


@router.get("/export")
@require_permission(Permission.INTERACTIONS_READ)
async def export_interactions(
    request,
    format: str = "json",
    date_from: str | None = None,
    date_to: str | None = None,
    is_simulation: bool | None = None,
):
    """Export interactions as JSON or CSV (org-scoped)."""

    from django.http import HttpResponse

    from apps.interactions.services.export import (
        export_csv,
        filtered_interactions,
        interaction_export_rows,
    )

    qs = filtered_interactions(
        organisation_id=request.auth.organisation_id,
        date_from=date_from,
        date_to=date_to,
        is_simulation=is_simulation,
    )
    rows = await interaction_export_rows(qs)
    fmt = (format or "json").lower()
    if fmt == "csv":
        body = export_csv(rows)
        return HttpResponse(
            body,
            content_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="interactions.csv"'},
        )
    return {"format": "json", "count": len(rows), "rows": rows}


@router.get("/{interaction_id}", response=InteractionRead)
async def get_interaction(request, interaction_id: UUID):
    interaction = await GetInteractionService(
        request.auth.organisation_id, interaction_id
    ).process()
    if not _can_read_interaction(request.auth):
        raise HttpError(403, "You cannot access this interaction.")
    return interaction


@router.post("/{interaction_id}/disposition", response={200: dict})
@require_permission(Permission.INTERACTIONS_DISPOSITION)
async def post_disposition(request, interaction_id: UUID, payload: DispositionInput):
    interaction = await GetInteractionService(
        request.auth.organisation_id, interaction_id
    ).process()
    try:
        updated = await SubmitDispositionService(
            interaction_id=interaction.id,
            code=payload.code,
            notes=payload.notes,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return {"id": str(updated.id), "disposition_code": updated.disposition_code}


@router.get("/{interaction_id}/timeline", response=TimelineOut)
@require_permission(Permission.INTERACTIONS_READ)
async def get_interaction_timeline(request, interaction_id: UUID):
    """Lifecycle, AI steps, tools, people and events on one ordered axis (INS-30)."""
    from apps.interactions.services.timeline import build_timeline

    interaction = await GetInteractionService(
        request.auth.organisation_id, interaction_id
    ).process()
    return {"items": await build_timeline(interaction)}


@router.post("/{interaction_id}/transfer", response={202: dict})
@require_permission(Permission.INTERACTIONS_TRANSFER)
async def post_transfer(request, interaction_id: UUID, payload: TransferInput):
    note = payload.handover_note.strip()
    if payload.mode == "warm" and not note:
        raise HttpError(
            422, "A warm transfer needs a handover note for the next person."
        )
    interaction = await GetInteractionService(
        request.auth.organisation_id, interaction_id
    ).process()
    try:
        result = await TransferInteractionService(
            interaction=interaction,
            queue_id=payload.queue_id,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    # The note and mode are part of the record, never dropped in the client (INT-21).
    await InteractionEvent.objects.acreate(
        organisation_id=interaction.organisation_id,
        interaction=interaction,
        source=InteractionEvent.Source.AGENT,
        source_scope="transfer",
        source_event_id=str(result.transfer_request_id),
        event_type="transfer.requested",
        occurred_at=timezone.now(),
        payload={
            "mode": payload.mode,
            "handover_note": note,
            "destination_queue_id": str(payload.queue_id),
            "requested_by": str(request.auth.user_id or ""),
        },
    )
    return {
        "status": "accepted",
        "interaction_id": str(interaction.id),
        "transfer_request_id": str(result.transfer_request_id),
    }


@router.post(
    "/{interaction_id}/assignments/{assignment_id}/accept",
    response={200: dict},
)
async def accept_interaction_assignment(
    request, interaction_id: UUID, assignment_id: UUID
):
    try:
        accepted = await AcceptAssignmentService(
            principal=request.auth,
            interaction_id=interaction_id,
            assignment_id=assignment_id,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return {
        "assignment_id": str(accepted.id),
        "status": accepted.status,
        "interaction_id": str(interaction_id),
    }


@router.post(
    "/{interaction_id}/assignments/{assignment_id}/reject",
    response={200: dict},
)
async def reject_interaction_assignment(
    request,
    interaction_id: UUID,
    assignment_id: UUID,
    payload: RejectAssignmentInput,
):
    try:
        rejected = await RejectAssignmentService(
            principal=request.auth,
            interaction_id=interaction_id,
            assignment_id=assignment_id,
            reason=payload.reason,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return {
        "assignment_id": str(rejected.id),
        "status": rejected.status,
        "interaction_id": str(interaction_id),
    }


@router.get("/{interaction_id}/recordings", response=list[RecordingRead])
@paginate(PageEnvelope)
@require_permission(Permission.RECORDINGS_READ)
async def get_interaction_recordings(request, interaction_id: UUID):
    await GetInteractionService(request.auth.organisation_id, interaction_id).process()
    return await ListRecordingsService(
        request.auth.organisation_id, interaction_id
    ).process()


@router.get(
    "/{interaction_id}/recordings/{recording_id}/playback",
    response=RecordingPlaybackRead,
)
@require_permission(Permission.RECORDINGS_READ)
async def get_recording_playback(request, interaction_id: UUID, recording_id: UUID):
    await GetInteractionService(request.auth.organisation_id, interaction_id).process()
    try:
        return await GetRecordingPlaybackService(
            organisation_id=request.auth.organisation_id,
            interaction_id=interaction_id,
            recording_id=recording_id,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc


@router.get("/{interaction_id}/transcripts", response=list[TranscriptRead])
@paginate(PageEnvelope)
@require_permission(Permission.TRANSCRIPTS_READ)
async def get_interaction_transcripts(request, interaction_id: UUID):
    await GetInteractionService(request.auth.organisation_id, interaction_id).process()
    return await ListTranscriptsService(
        request.auth.organisation_id, interaction_id
    ).process()


@router.get("/{interaction_id}/summary", response=InteractionSummaryRead)
async def get_interaction_summary(request, interaction_id: UUID):
    await GetInteractionService(request.auth.organisation_id, interaction_id).process()
    if not _can_read_interaction(request.auth):
        raise HttpError(403, "You cannot access this interaction.")
    return await GetInteractionSummaryService(
        organisation_id=request.auth.organisation_id,
        interaction_id=interaction_id,
    ).process()


@router.get("/{interaction_id}/tools", response=list[InteractionToolOut])
@paginate(PageEnvelope)
async def get_interaction_tools(request, interaction_id: UUID):
    await GetInteractionService(request.auth.organisation_id, interaction_id).process()
    if not _can_read_interaction(request.auth):
        raise HttpError(403, "You cannot access this interaction.")
    return await ListInteractionToolsService(
        request.auth.organisation_id, interaction_id
    ).process()


@router.post(
    "/{interaction_id}/summaries/{version}/review",
    response={200: dict},
)
@require_permission(Permission.SUMMARIES_REVIEW)
async def review_interaction_summary(request, interaction_id: UUID, version: int):
    if version < 1:
        raise HttpError(422, "Summary version must be positive.")
    await GetInteractionService(request.auth.organisation_id, interaction_id).process()
    summary = await ReviewSummaryService(
        organisation_id=request.auth.organisation_id,
        interaction_id=interaction_id,
        version=version,
        user_id=request.auth.user_id,
    ).process()
    return {
        "interaction_id": str(interaction_id),
        "version": version,
        "status": summary.status,
    }
