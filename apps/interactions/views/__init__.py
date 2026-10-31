"""Interaction API endpoints.

Handlers resolve an authenticated principal and an organisation-scoped
interaction. Fast lookups by UUID are not a substitute for authorisation: the
query is always scoped to the principal's organisation.
"""

from __future__ import annotations

from uuid import UUID

from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Router
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer
from apps.interactions.models import (
    CallRecording,
    CallTranscript,
    Interaction,
    InteractionAssignment,
    InteractionSummary,
)
from apps.interactions.schemas import (
    DispositionInput,
    InteractionRead,
    RecordingRead,
    RejectAssignmentInput,
    TranscriptRead,
    TransferInput,
)
from apps.interactions.services import submit_disposition

router = Router(tags=["interactions"], auth=UniversalAuthBearer())


def get_authorised_interaction(request, interaction_id: UUID) -> Interaction:
    principal = request.auth
    return get_object_or_404(
        Interaction.objects.select_related("queue", "customer").filter(
            organisation_id=principal.organisation_id,
        ),
        id=interaction_id,
    )


@router.get("", response=list[InteractionRead])
def list_interactions(request, status: str | None = None):
    request.auth.require(Permission.INTERACTIONS_READ)
    qs = Interaction.objects.select_related("queue", "customer").filter(
        organisation_id=request.auth.organisation_id
    )
    if status:
        qs = qs.filter(status=status)
    return qs.order_by("-created_at")[:100]


@router.get("/{interaction_id}", response=InteractionRead)
def get_interaction(request, interaction_id: UUID):
    interaction = get_authorised_interaction(request, interaction_id)
    principal = request.auth
    if not (
        principal.has_permission(Permission.INTERACTIONS_READ_QUEUE)
        or principal.has_permission(Permission.INTERACTIONS_READ_ASSIGNED)
    ):
        raise HttpError(403, "You cannot access this interaction.")
    return interaction


@router.post("/{interaction_id}/disposition", response={200: dict})
def post_disposition(
    request,
    interaction_id: UUID,
    payload: DispositionInput,
):
    interaction = get_authorised_interaction(request, interaction_id)
    request.auth.require(Permission.INTERACTIONS_DISPOSITION)
    try:
        updated = submit_disposition(
            interaction_id=interaction.id,
            code=payload.code,
            notes=payload.notes,
            actor=request.auth,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return {"id": str(updated.id), "disposition_code": updated.disposition_code}


@router.post("/{interaction_id}/transfer", response={202: dict})
def post_transfer(
    request,
    interaction_id: UUID,
    payload: TransferInput,
):
    interaction = get_authorised_interaction(request, interaction_id)
    request.auth.require(Permission.INTERACTIONS_TRANSFER)
    # Transfer must be coordinated with the telephony provider. This endpoint
    # only records the request and returns 202; it must not claim the external
    # call has moved.
    from apps.routing.services import request_transfer

    try:
        result = request_transfer(
            interaction=interaction,
            destination_queue_id=payload.queue_id,
            actor=request.auth,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return {
        "status": "accepted",
        "interaction_id": str(interaction.id),
        "transfer_request_id": str(result.transfer_request_id),
    }


def _agent_profile_for_principal(request):
    from apps.workforce.models import AgentProfile

    profile = (
        AgentProfile.objects.filter(
            organisation_id=request.auth.organisation_id,
            membership__user_id=request.auth.user_id,
        ).first()
    )
    if profile is None:
        raise HttpError(403, "No agent profile for this user.")
    return profile


def _get_authorised_assignment(request, interaction_id: UUID, assignment_id: UUID):
    interaction = get_authorised_interaction(request, interaction_id)
    assignment = get_object_or_404(
        InteractionAssignment.objects.select_related("agent"),
        id=assignment_id,
        interaction=interaction,
    )
    return assignment


@router.post(
    "/{interaction_id}/assignments/{assignment_id}/accept",
    response={200: dict},
)
def accept_interaction_assignment(request, interaction_id: UUID, assignment_id: UUID):
    from apps.routing.services import accept_assignment

    agent = _agent_profile_for_principal(request)
    assignment = _get_authorised_assignment(request, interaction_id, assignment_id)
    if assignment.agent_id != agent.id:
        raise HttpError(403, "This assignment was not offered to you.")
    request.auth.require(Permission.INTERACTIONS_READ_ASSIGNED)
    try:
        accepted = accept_assignment(assignment=assignment, agent=agent)
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return {
        "assignment_id": str(accepted.id),
        "status": accepted.status,
        "interaction_id": str(interaction_id),
    }


@router.post(
    "/{interaction_id}/assignments/{assignment_id}/reject",
    response={200: dict},
)
def reject_interaction_assignment(
    request, interaction_id: UUID, assignment_id: UUID, payload: RejectAssignmentInput
):
    from apps.routing.services import reject_assignment

    agent = _agent_profile_for_principal(request)
    assignment = _get_authorised_assignment(request, interaction_id, assignment_id)
    if assignment.agent_id != agent.id:
        raise HttpError(403, "This assignment was not offered to you.")
    request.auth.require(Permission.INTERACTIONS_READ_ASSIGNED)
    try:
        rejected = reject_assignment(
            assignment=assignment, reason=payload.reason
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return {
        "assignment_id": str(rejected.id),
        "status": rejected.status,
        "interaction_id": str(interaction_id),
    }


@router.get("/{interaction_id}/recordings", response=list[RecordingRead])
def get_interaction_recordings(request, interaction_id: UUID):
    interaction = get_authorised_interaction(request, interaction_id)
    request.auth.require(Permission.RECORDINGS_READ)
    return CallRecording.objects.filter(interaction=interaction).order_by(
        "-created_at"
    )


@router.get("/{interaction_id}/transcripts", response=list[TranscriptRead])
def get_interaction_transcripts(request, interaction_id: UUID):
    interaction = get_authorised_interaction(request, interaction_id)
    request.auth.require(Permission.TRANSCRIPTS_READ)
    return CallTranscript.objects.filter(interaction=interaction).order_by(
        "-created_at"
    )


@router.post(
    "/{interaction_id}/summaries/{version}/review",
    response={200: dict},
)
def review_interaction_summary(request, interaction_id: UUID, version: int):
    if version < 1:
        raise HttpError(422, "Summary version must be positive.")
    interaction = get_authorised_interaction(request, interaction_id)
    request.auth.require(Permission.SUMMARIES_REVIEW)
    summary = get_object_or_404(
        InteractionSummary,
        interaction=interaction,
        version=version,
    )
    summary.status = InteractionSummary.Status.REVIEWED
    summary.reviewed_by_id = request.auth.user_id
    summary.reviewed_at = timezone.now()
    summary.save(
        update_fields=["status", "reviewed_by", "reviewed_at", "updated_at"]
    )
    return {
        "interaction_id": str(interaction.id),
        "version": version,
        "status": summary.status,
    }
