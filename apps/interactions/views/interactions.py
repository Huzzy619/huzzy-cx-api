"""Interaction routes."""

from uuid import UUID

from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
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
from apps.interactions.services.postcall import quality
from apps.interactions.services.reading.access import (
    AcceptAssignmentService,
    GetInteractionService,
    GetInteractionSummaryService,
    GetRecordingPlaybackService,
    ListInteractionToolsService,
    ListRecordingsService,
    ListTranscriptsService,
    PageInteractionsService,
    RejectAssignmentService,
    RequestTransferService,
    ReviewSummaryService,
    SubmitDispositionService,
)
from apps.interactions.utils import can_read_interaction

router = Router(tags=["interactions"], auth=UniversalAuthBearer())


@router.get("/quality", response=list[QualityEvaluationOut])
@paginate(PageEnvelope)
@require_permission(Permission.INTERACTIONS_READ)
async def list_quality(
    request, status: str | None = None, interaction_id: UUID | None = None
):
    """Reviewers see all evaluations; others see the ones they handled.

    Used by: web QA Studio (/app/supervisor/qa-studio) and the conversation page;
    mobile Quality and the conversation page.
    """

    return await quality.list_evaluations(
        principal=request.auth, status=status, interaction_id=interaction_id
    )


@router.get("/quality/{evaluation_id}", response=QualityEvaluationOut)
@require_permission(Permission.INTERACTIONS_READ)
async def get_quality(request, evaluation_id: UUID):
    """One quality review: scores, evidence, notes and the agent's response.

    Used by: web review page (/app/supervisor/qa-studio/[id]); mobile review page.
    """

    return await quality.get_evaluation(
        principal=request.auth, evaluation_id=evaluation_id
    )


@router.post("/quality/{evaluation_id}/notes", response=QualityEvaluationOut)
@require_permission(Permission.INTERACTIONS_READ)
async def add_quality_note(request, evaluation_id: UUID, payload: QualityNoteInput):
    """Add a reviewer's note to a quality review.

    Used by: web review page and conversation page; mobile review page.
    """

    return await quality.add_note(
        principal=request.auth, evaluation_id=evaluation_id, body=payload.body
    )


@router.post("/quality/{evaluation_id}/ack", response=QualityEvaluationOut)
@require_permission(Permission.INTERACTIONS_READ)
async def acknowledge_quality(request, evaluation_id: UUID, payload: QualityAckInput):
    """The agent's answer to their review: accept it or dispute it, with a note.

    Used by: web review page and conversation page; mobile review page.
    """

    return await quality.acknowledge(
        principal=request.auth,
        evaluation_id=evaluation_id,
        decision=payload.decision,
        note=payload.note,
    )


@router.post("/quality/{evaluation_id}/retry", response={202: QualityRetryOut})
@require_permission(Permission.INTERACTIONS_READ)
async def retry_quality(request, evaluation_id: UUID):
    """Grade a conversation again after grading failed.

    Used by: no app screen yet.
    """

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
    `q` searches the customer's name, reference or exact phone.

    Used by: web Conversations (/app/interactions), Overview and the customer page;
    mobile Conversations; also the public API, with an API key.
    """

    return await PageInteractionsService(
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
    """Export interactions as JSON or CSV (org-scoped).

    Used by: web Reports, Export; also the public API, with an API key.
    """

    from django.http import HttpResponse

    from apps.interactions.services.reading.export import (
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
    """One conversation with its status, people and channel.

    Used by: web conversation page (/app/interactions/[id]), Approvals and the desk;
    mobile conversation page; also the public API, with an API key.
    """

    interaction = await GetInteractionService(
        request.auth.organisation_id, interaction_id
    ).process()

    if not can_read_interaction(request.auth):
        raise HttpError(403, "You cannot access this interaction.")

    return interaction


@router.post("/{interaction_id}/disposition", response={200: dict})
@require_permission(Permission.INTERACTIONS_DISPOSITION)
async def post_disposition(request, interaction_id: UUID, payload: DispositionInput):
    """Set a conversation's outcome without finishing it.

    The apps use the desk's wrap-up instead.

    Used by: no app calls it yet.
    """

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
        raise kora_http(exc) from exc

    return {"id": str(updated.id), "disposition_code": updated.disposition_code}


@router.get("/{interaction_id}/timeline", response=TimelineOut)
@require_permission(Permission.INTERACTIONS_READ)
async def get_interaction_timeline(request, interaction_id: UUID):
    """Lifecycle, AI steps, tools, people and events on one ordered axis (INS-30).

    Used by: web conversation page and Intervene; mobile conversation page; also the
    public API, with an API key.
    """

    from apps.interactions.services.reading.timeline import build_timeline

    interaction = await GetInteractionService(
        request.auth.organisation_id, interaction_id
    ).process()
    return {"items": await build_timeline(interaction)}


@router.post("/{interaction_id}/transfer", response={202: dict})
@require_permission(Permission.INTERACTIONS_TRANSFER)
async def post_transfer(request, interaction_id: UUID, payload: TransferInput):
    """Move a conversation to another queue, with a note for the next person.

    Used by: web Omnichannel and Intervene, Transfer dialog; mobile Desk and call
    screen.
    """

    return 202, await RequestTransferService(
        organisation_id=request.auth.organisation_id,
        interaction_id=interaction_id,
        queue_id=payload.queue_id,
        mode=payload.mode,
        handover_note=payload.handover_note,
        actor=request.auth,
    ).process()


@router.post(
    "/{interaction_id}/assignments/{assignment_id}/accept",
    response={200: dict},
)
async def accept_interaction_assignment(
    request, interaction_id: UUID, assignment_id: UUID
):
    """Accept an assignment by conversation.

    The desk uses ``/workspace/offers`` instead.

    Used by: no app calls it yet.
    """

    try:
        accepted = await AcceptAssignmentService(
            principal=request.auth,
            interaction_id=interaction_id,
            assignment_id=assignment_id,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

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
    """Decline an assignment by conversation.

    The desk uses ``/workspace/offers`` instead.

    Used by: no app calls it yet.
    """

    try:
        rejected = await RejectAssignmentService(
            principal=request.auth,
            interaction_id=interaction_id,
            assignment_id=assignment_id,
            reason=payload.reason,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return {
        "assignment_id": str(rejected.id),
        "status": rejected.status,
        "interaction_id": str(interaction_id),
    }


@router.get("/{interaction_id}/recordings", response=list[RecordingRead])
@paginate(PageEnvelope)
@require_permission(Permission.RECORDINGS_READ)
async def get_interaction_recordings(request, interaction_id: UUID):
    """The recordings of a conversation, without their audio links.

    Used by: web conversation page and QA review page; mobile conversation page;
    also the public API, with an API key.
    """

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
    """A short-lived link to play one recording.

    Used by: web conversation page and QA review page, Play; mobile conversation
    page; also the public API, with an API key.
    """

    await GetInteractionService(request.auth.organisation_id, interaction_id).process()
    try:
        return await GetRecordingPlaybackService(
            organisation_id=request.auth.organisation_id,
            interaction_id=interaction_id,
            recording_id=recording_id,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.get("/{interaction_id}/transcripts", response=list[TranscriptRead])
@paginate(PageEnvelope)
@require_permission(Permission.TRANSCRIPTS_READ)
async def get_interaction_transcripts(request, interaction_id: UUID):
    """The transcripts of a conversation.

    Used by: web conversation page and QA review page; mobile conversation page;
    also the public API, with an API key.
    """

    await GetInteractionService(request.auth.organisation_id, interaction_id).process()
    return await ListTranscriptsService(
        request.auth.organisation_id, interaction_id
    ).process()


@router.get("/{interaction_id}/summary", response=InteractionSummaryRead)
async def get_interaction_summary(request, interaction_id: UUID):
    """The AI summary of a conversation.

    Used by: web conversation page and Approvals; mobile conversation page and
    Wrap-up; also the public API, with an API key.
    """

    await GetInteractionService(request.auth.organisation_id, interaction_id).process()

    if not can_read_interaction(request.auth):
        raise HttpError(403, "You cannot access this interaction.")

    return await GetInteractionSummaryService(
        organisation_id=request.auth.organisation_id,
        interaction_id=interaction_id,
    ).process()


@router.get("/{interaction_id}/tools", response=list[InteractionToolOut])
@paginate(PageEnvelope)
async def get_interaction_tools(request, interaction_id: UUID):
    """What the AI agent did in a conversation: each tool, its result and how long it
    took.

    Used by: web conversation page; mobile conversation page; also the public API,
    with an API key.
    """

    await GetInteractionService(request.auth.organisation_id, interaction_id).process()

    if not can_read_interaction(request.auth):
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
    """Mark one version of the AI summary as reviewed.

    Used by: no app screen yet.
    """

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
