"""Interaction routes."""

from __future__ import annotations

from uuid import UUID

from ninja import Router
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer
from apps.interactions.schemas import (
    DispositionInput,
    InteractionRead,
    RecordingRead,
    RejectAssignmentInput,
    TranscriptRead,
    TransferInput,
)
from apps.interactions.services.access import (
    AcceptAssignmentService,
    GetInteractionService,
    ListInteractionsService,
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


@router.get("", response=list[InteractionRead])
async def list_interactions(request, status: str | None = None):
    request.auth.require(Permission.INTERACTIONS_READ)
    return await ListInteractionsService(
        request.auth.organisation_id, status
    ).process()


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
async def get_interaction_recordings(request, interaction_id: UUID):
    await GetInteractionService(request.auth.organisation_id, interaction_id).process()
    request.auth.require(Permission.RECORDINGS_READ)
    return await ListRecordingsService(
        request.auth.organisation_id, interaction_id
    ).process()


@router.get("/{interaction_id}/transcripts", response=list[TranscriptRead])
async def get_interaction_transcripts(request, interaction_id: UUID):
    await GetInteractionService(request.auth.organisation_id, interaction_id).process()
    request.auth.require(Permission.TRANSCRIPTS_READ)
    return await ListTranscriptsService(
        request.auth.organisation_id, interaction_id
    ).process()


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
