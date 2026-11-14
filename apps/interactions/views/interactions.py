"""Interaction routes."""

from __future__ import annotations

from uuid import UUID

from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer
from apps.integrations.models import ToolInvocation
from apps.interactions.models import QualityEvaluation
from apps.interactions.schemas import (
    DispositionInput,
    InteractionRead,
    InteractionSummaryRead,
    RecordingPlaybackRead,
    RecordingRead,
    RejectAssignmentInput,
    TranscriptRead,
    TransferInput,
)
from apps.interactions.services.access import (
    AcceptAssignmentService,
    GetInteractionService,
    GetInteractionSummaryService,
    GetRecordingPlaybackService,
    ListInteractionsService,
    ListRecordingsService,
    ListTranscriptsService,
    RejectAssignmentService,
    ReviewSummaryService,
    SubmitDispositionService,
    TransferInteractionService,
)
from apps.voice_agents.models import VoiceToolInvocation

router = Router(tags=["interactions"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


def _can_read_interaction(principal) -> bool:
    return principal.has_permission(
        Permission.INTERACTIONS_READ_QUEUE
    ) or principal.has_permission(Permission.INTERACTIONS_READ_ASSIGNED)


def _card_status(status: str) -> str:
    if status == "requested":
        return "pending"
    if status in {"succeeded", "success"}:
        return "succeeded"
    return "failed"


async def _quality_rows(organisation_id):
    return [
        {
            "id": str(row.id),
            "interaction_id": str(row.interaction_id),
            "rubric_key": row.rubric_key,
            "total_score": row.total_score,
            "status": row.status,
            "created_at": row.created_at,
        }
        async for row in QualityEvaluation.objects.filter(
            organisation_id=organisation_id
        )
    ]


async def _tool_rows(organisation_id, interaction_id):
    items = []
    voice = VoiceToolInvocation.objects.filter(
        organisation_id=organisation_id, interaction_id=interaction_id
    )
    async for row in voice:
        items.append(
            {
                "id": str(row.id),
                "tool_name": row.tool_name,
                "status": _card_status(row.status),
                "raw_status": row.status,
                "error_code": row.error_code,
                "result": row.result,
                "created_at": row.created_at,
            }
        )
    integration = ToolInvocation.objects.filter(
        organisation_id=organisation_id, interaction_id=interaction_id
    )
    async for row in integration:
        items.append(
            {
                "id": str(row.id),
                "tool_name": row.tool_name,
                "status": _card_status(row.status),
                "raw_status": row.status,
                "error_code": row.error_code,
                "result": row.result_summary,
                "created_at": row.created_at,
            }
        )
    items.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
    return items


@router.get("/quality", response=list[dict])
@paginate(PageEnvelope)
async def list_quality(request):
    request.auth.require(Permission.INTERACTIONS_READ)
    return await _quality_rows(request.auth.organisation_id)


@router.get("", response=list[InteractionRead])
@paginate(PageEnvelope)
async def list_interactions(request, status: str | None = None):
    request.auth.require(Permission.INTERACTIONS_READ)
    return await ListInteractionsService(request.auth.organisation_id, status).process()


@router.get("/export")
async def export_interactions(
    request,
    format: str = "json",
    date_from: str | None = None,
    date_to: str | None = None,
    is_simulation: bool | None = None,
):
    """Export interactions as JSON or CSV (org-scoped)."""

    request.auth.require(Permission.INTERACTIONS_READ)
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
async def post_disposition(request, interaction_id: UUID, payload: DispositionInput):
    interaction = await GetInteractionService(
        request.auth.organisation_id, interaction_id
    ).process()
    request.auth.require(Permission.INTERACTIONS_DISPOSITION)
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


@router.post("/{interaction_id}/transfer", response={202: dict})
async def post_transfer(request, interaction_id: UUID, payload: TransferInput):
    interaction = await GetInteractionService(
        request.auth.organisation_id, interaction_id
    ).process()
    request.auth.require(Permission.INTERACTIONS_TRANSFER)
    try:
        result = await TransferInteractionService(
            interaction=interaction,
            queue_id=payload.queue_id,
            actor=request.auth,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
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
async def get_interaction_recordings(request, interaction_id: str):
    await GetInteractionService(request.auth.organisation_id, interaction_id).process()
    request.auth.require(Permission.RECORDINGS_READ)
    return await ListRecordingsService(
        request.auth.organisation_id, interaction_id
    ).process()


@router.get(
    "/{interaction_id}/recordings/{recording_id}/playback",
    response=RecordingPlaybackRead,
)
async def get_recording_playback(request, interaction_id: UUID, recording_id: UUID):
    await GetInteractionService(request.auth.organisation_id, interaction_id).process()
    request.auth.require(Permission.RECORDINGS_READ)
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
async def get_interaction_transcripts(request, interaction_id: str):
    await GetInteractionService(request.auth.organisation_id, interaction_id).process()
    request.auth.require(Permission.TRANSCRIPTS_READ)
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


@router.get("/{interaction_id}/tools", response=list[dict])
@paginate(PageEnvelope)
async def get_interaction_tools(request, interaction_id: str):
    await GetInteractionService(request.auth.organisation_id, interaction_id).process()
    if not _can_read_interaction(request.auth):
        raise HttpError(403, "You cannot access this interaction.")
    return await _tool_rows(request.auth.organisation_id, interaction_id)


@router.post(
    "/{interaction_id}/summaries/{version}/review",
    response={200: dict},
)
async def review_interaction_summary(request, interaction_id: UUID, version: int):
    if version < 1:
        raise HttpError(422, "Summary version must be positive.")
    await GetInteractionService(request.auth.organisation_id, interaction_id).process()
    request.auth.require(Permission.SUMMARIES_REVIEW)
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
