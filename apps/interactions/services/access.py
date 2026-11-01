"""Organisation-scoped interaction reads and agent actions."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from asgiref.sync import sync_to_async
from django.http import Http404
from django.utils import timezone
from ninja.errors import HttpError

from apps.common.base_service import BaseService
from apps.common.permissions import Permission
from apps.interactions.models import Interaction, InteractionSummary
from apps.interactions.repositories import (
    call_recording_repository,
    call_transcript_repository,
    interaction_assignment_repository,
    interaction_repository,
    interaction_summary_repository,
)
from apps.interactions.services.events import submit_disposition
from apps.workforce.repositories import agent_profile_repository


def authorised_interaction(*, organisation_id, interaction_id: UUID) -> Interaction:
    interaction = interaction_repository.in_organisation(
        organisation_id=organisation_id,
        interaction_id=interaction_id,
    )
    if interaction is None:
        raise Http404
    return interaction


class ListInteractionsService(BaseService):
    def __init__(self, organisation_id, status: str | None):
        self.organisation_id = organisation_id
        self.status = status

    async def process(self, *args: Any, **kwargs: Any):
        return await sync_to_async(interaction_repository.for_organisation)(
            self.organisation_id, self.status
        )


class GetInteractionService(BaseService):
    def __init__(self, organisation_id, interaction_id: UUID):
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id

    async def process(self, *args: Any, **kwargs: Any) -> Interaction:
        return await sync_to_async(authorised_interaction)(
            organisation_id=self.organisation_id,
            interaction_id=self.interaction_id,
        )


class SubmitDispositionService(BaseService):
    def __init__(self, *, interaction_id, code: str, notes: str, actor):
        self.interaction_id = interaction_id
        self.code = code
        self.notes = notes
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any) -> Interaction:
        return await sync_to_async(submit_disposition)(
            interaction_id=self.interaction_id,
            code=self.code,
            notes=self.notes,
            actor=self.actor,
        )


class TransferInteractionService(BaseService):
    def __init__(self, *, interaction, queue_id, actor):
        self.interaction = interaction
        self.queue_id = queue_id
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any):
        from apps.routing.services import request_transfer

        return await sync_to_async(request_transfer)(
            interaction=self.interaction,
            destination_queue_id=self.queue_id,
            actor=self.actor,
        )


def _agent(*, organisation_id, user_id):
    profile = agent_profile_repository.for_principal(
        organisation_id=organisation_id, user_id=user_id
    )
    if profile is None:
        raise HttpError(403, "No agent profile for this user.")
    return profile


def _assignment(*, organisation_id, interaction_id, assignment_id, user_id):
    interaction = authorised_interaction(
        organisation_id=organisation_id, interaction_id=interaction_id
    )
    assignment = interaction_assignment_repository.for_interaction(
        interaction=interaction, assignment_id=assignment_id
    )
    if assignment is None:
        raise Http404
    agent = _agent(organisation_id=organisation_id, user_id=user_id)
    if assignment.agent_id != agent.id:
        raise HttpError(403, "This assignment was not offered to you.")
    return assignment, agent


class AcceptAssignmentService(BaseService):
    def __init__(self, *, principal, interaction_id, assignment_id):
        self.principal = principal
        self.interaction_id = interaction_id
        self.assignment_id = assignment_id

    async def process(self, *args: Any, **kwargs: Any):
        from apps.routing.services import accept_assignment

        def _run():
            assignment, agent = _assignment(
                organisation_id=self.principal.organisation_id,
                interaction_id=self.interaction_id,
                assignment_id=self.assignment_id,
                user_id=self.principal.user_id,
            )
            self.principal.require(Permission.INTERACTIONS_READ_ASSIGNED)
            return accept_assignment(assignment=assignment, agent=agent)

        return await sync_to_async(_run)()


class RejectAssignmentService(BaseService):
    def __init__(self, *, principal, interaction_id, assignment_id, reason: str):
        self.principal = principal
        self.interaction_id = interaction_id
        self.assignment_id = assignment_id
        self.reason = reason

    async def process(self, *args: Any, **kwargs: Any):
        from apps.routing.services import reject_assignment

        def _run():
            assignment, _agent_profile = _assignment(
                organisation_id=self.principal.organisation_id,
                interaction_id=self.interaction_id,
                assignment_id=self.assignment_id,
                user_id=self.principal.user_id,
            )
            self.principal.require(Permission.INTERACTIONS_READ_ASSIGNED)
            return reject_assignment(assignment=assignment, reason=self.reason)

        return await sync_to_async(_run)()


class ListRecordingsService(BaseService):
    def __init__(self, organisation_id, interaction_id: UUID):
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id

    async def process(self, *args: Any, **kwargs: Any):
        def _run():
            interaction = authorised_interaction(
                organisation_id=self.organisation_id,
                interaction_id=self.interaction_id,
            )
            return call_recording_repository.for_interaction(interaction)

        return await sync_to_async(_run)()


class ListTranscriptsService(BaseService):
    def __init__(self, organisation_id, interaction_id: UUID):
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id

    async def process(self, *args: Any, **kwargs: Any):
        def _run():
            interaction = authorised_interaction(
                organisation_id=self.organisation_id,
                interaction_id=self.interaction_id,
            )
            return call_transcript_repository.for_interaction(interaction)

        return await sync_to_async(_run)()


def review_summary(*, organisation_id, interaction_id, version: int, user_id):
    if version < 1:
        raise HttpError(422, "Summary version must be positive.")
    interaction = authorised_interaction(
        organisation_id=organisation_id, interaction_id=interaction_id
    )
    summary = interaction_summary_repository.for_version(
        interaction=interaction, version=version
    )
    if summary is None:
        raise Http404
    summary.status = InteractionSummary.Status.REVIEWED
    summary.reviewed_by_id = user_id
    summary.reviewed_at = timezone.now()
    summary.save(update_fields=["status", "reviewed_by", "reviewed_at", "updated_at"])
    return summary


class ReviewSummaryService(BaseService):
    def __init__(self, *, organisation_id, interaction_id, version: int, user_id):
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id
        self.version = version
        self.user_id = user_id

    async def process(self, *args: Any, **kwargs: Any):
        return await sync_to_async(review_summary)(
            organisation_id=self.organisation_id,
            interaction_id=self.interaction_id,
            version=self.version,
            user_id=self.user_id,
        )
