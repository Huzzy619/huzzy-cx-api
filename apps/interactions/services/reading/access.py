"""Organisation-scoped interaction reads and agent actions."""

from datetime import timedelta
from typing import Any
from uuid import UUID

from django.http import Http404
from django.utils import timezone
from ninja.errors import HttpError

from apps.common.base_service import BaseService
from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PagedRows
from apps.common.permissions import Permission
from apps.integrations.models import ToolInvocation
from apps.interactions.cache import COUNT_CACHED_FROM, interaction_count_cache
from apps.interactions.models import Interaction, InteractionEvent, InteractionSummary
from apps.interactions.repositories import (
    call_recording_repository,
    call_transcript_repository,
    interaction_assignment_repository,
    interaction_event_repository,
    interaction_repository,
    interaction_summary_repository,
)
from apps.interactions.services.lifecycle.events import submit_disposition
from apps.voice_agents.models import VoiceToolInvocation
from apps.workforce.repositories import agent_profile_repository


def _card_status(status: str) -> str:
    if status == "requested":
        return "pending"
    if status in {"succeeded", "success"}:
        return "succeeded"

    return "failed"


# An agent tool that calls an integration is recorded twice: once as the agent's
# tool call and once as the HTTP call it made, a moment later.
SAME_CALL_WINDOW = timedelta(seconds=10)


async def interaction_tool_calls(organisation_id, interaction_id) -> list[dict]:
    """Every tool call in a conversation, oldest first, each listed once."""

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

    agent_calls = list(items)
    integration = ToolInvocation.objects.filter(
        organisation_id=organisation_id, interaction_id=interaction_id
    )
    async for row in integration:
        if _made_by_agent_tool(row, agent_calls):
            continue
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

    items.sort(key=lambda item: (item["created_at"], item["id"]))
    return items


def _made_by_agent_tool(row, agent_calls: list[dict]) -> bool:
    return any(
        call["tool_name"] == row.tool_name
        and timedelta(0) <= row.created_at - call["created_at"] <= SAME_CALL_WINDOW
        for call in agent_calls
    )


class ListInteractionToolsService(BaseService):
    def __init__(self, organisation_id, interaction_id):
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id

    async def process(self, *args: Any, **kwargs: Any):
        items = await interaction_tool_calls(self.organisation_id, self.interaction_id)
        return list(reversed(items))


async def authorised_interaction(
    *, organisation_id, interaction_id: UUID
) -> Interaction:
    interaction = await interaction_repository.in_organisation(
        organisation_id=organisation_id,
        interaction_id=interaction_id,
    )
    if interaction is None:
        raise Http404

    return interaction


class ListInteractionsService(BaseService):
    def __init__(
        self,
        organisation_id,
        status: str | None,
        customer_id=None,
        *,
        view: str | None = None,
        membership_id=None,
        q: str | None = None,
        channel: str | None = None,
        started_from=None,
        started_to=None,
    ):
        self.organisation_id = organisation_id
        self.status = status
        self.customer_id = customer_id
        self.view = view
        self.membership_id = membership_id
        self.q = q
        self.channel = channel
        self.started_from = started_from
        self.started_to = started_to

    async def process(self, *args: Any, **kwargs: Any) -> Any:
        return await interaction_repository.for_organisation(
            self.organisation_id,
            self.status,
            self.customer_id,
            view=self.view,
            membership_id=self.membership_id,
            q=self.q,
            channel=self.channel,
            started_from=self.started_from,
            started_to=self.started_to,
        )


class PageInteractionsService(ListInteractionsService):
    """The conversations list for a page, with a total that may be 15 seconds
    old once there are too many to count on every view."""

    async def process(self, *args: Any, **kwargs: Any) -> PagedRows:
        rows = await super().process()
        return PagedRows(rows, count=lambda: self._total(rows))

    async def _total(self, rows) -> int:
        filters = {name: str(value) for name, value in vars(self).items()}
        scope = {"scope_id": self.organisation_id}
        known = await interaction_count_cache.aget(filters, **scope)
        if known is not None:
            return known

        total = await rows.acount()
        if total >= COUNT_CACHED_FROM:
            await interaction_count_cache.aset(total, filters, **scope)

        return total


class GetInteractionService(BaseService):
    def __init__(self, organisation_id, interaction_id: UUID):
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id

    async def process(self, *args: Any, **kwargs: Any) -> Interaction:
        return await authorised_interaction(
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
        return await submit_disposition(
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

        return await request_transfer(
            interaction=self.interaction,
            destination_queue_id=self.queue_id,
            actor=self.actor,
        )


class RequestTransferService(BaseService):
    """Transfer to a queue and record the mode and handover note (INT-21).

    Errors from the transfer itself become plain HTTP errors, as the desk
    expects; a missing interaction keeps its own error.
    """

    def __init__(
        self,
        *,
        organisation_id,
        interaction_id: UUID,
        queue_id,
        mode: str,
        handover_note: str,
        actor,
    ):
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id
        self.queue_id = queue_id
        self.mode = mode
        self.handover_note = handover_note
        self.actor = actor

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        note = self.handover_note.strip()
        if self.mode == "warm" and not note:
            raise HttpError(
                422, "A warm transfer needs a handover note for the next person."
            )

        interaction = await GetInteractionService(
            self.organisation_id, self.interaction_id
        ).process()

        try:
            result = await TransferInteractionService(
                interaction=interaction,
                queue_id=self.queue_id,
                actor=self.actor,
            ).process()
        except KoraError as exc:
            raise kora_http(exc) from exc

        # The note and mode are part of the record, never dropped in the client.
        await interaction_event_repository.acreate(
            organisation_id=interaction.organisation_id,
            interaction=interaction,
            source=InteractionEvent.Source.AGENT,
            source_scope="transfer",
            source_event_id=str(result.transfer_request_id),
            event_type="transfer.requested",
            occurred_at=timezone.now(),
            payload={
                "mode": self.mode,
                "handover_note": note,
                "destination_queue_id": str(self.queue_id),
                "requested_by": str(self.actor.user_id or ""),
            },
        )

        return {
            "status": "accepted",
            "interaction_id": str(interaction.id),
            "transfer_request_id": str(result.transfer_request_id),
        }


async def _agent(*, organisation_id, user_id):
    profile = await agent_profile_repository.afor_principal(
        organisation_id=organisation_id, user_id=user_id
    )
    if profile is None:
        raise HttpError(403, "No agent profile for this user.")

    return profile


async def _assignment(*, organisation_id, interaction_id, assignment_id, user_id):
    interaction = await authorised_interaction(
        organisation_id=organisation_id, interaction_id=interaction_id
    )
    assignment = await interaction_assignment_repository.for_interaction(
        interaction=interaction, assignment_id=assignment_id
    )
    if assignment is None:
        raise Http404

    agent = await _agent(organisation_id=organisation_id, user_id=user_id)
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

        assignment, agent = await _assignment(
            organisation_id=self.principal.organisation_id,
            interaction_id=self.interaction_id,
            assignment_id=self.assignment_id,
            user_id=self.principal.user_id,
        )

        self.principal.require(Permission.INTERACTIONS_READ_ASSIGNED)

        return await accept_assignment(assignment=assignment, agent=agent)


class RejectAssignmentService(BaseService):
    def __init__(self, *, principal, interaction_id, assignment_id, reason: str):
        self.principal = principal
        self.interaction_id = interaction_id
        self.assignment_id = assignment_id
        self.reason = reason

    async def process(self, *args: Any, **kwargs: Any):
        from apps.routing.services import reject_assignment

        assignment, _agent_profile = await _assignment(
            organisation_id=self.principal.organisation_id,
            interaction_id=self.interaction_id,
            assignment_id=self.assignment_id,
            user_id=self.principal.user_id,
        )

        self.principal.require(Permission.INTERACTIONS_READ_ASSIGNED)

        return await reject_assignment(assignment=assignment, reason=self.reason)


class ListRecordingsService(BaseService):
    def __init__(self, organisation_id, interaction_id: UUID):
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id

    async def process(self, *args: Any, **kwargs: Any):
        interaction = await authorised_interaction(
            organisation_id=self.organisation_id,
            interaction_id=self.interaction_id,
        )
        return await call_recording_repository.for_interaction(interaction)


class ListTranscriptsService(BaseService):
    def __init__(self, organisation_id, interaction_id: UUID):
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id

    async def process(self, *args: Any, **kwargs: Any):
        from apps.interactions.services.transcripts.artifacts import (
            get_transcript_payload,
            get_transcript_text,
            turns_from_payload,
        )

        interaction = await authorised_interaction(
            organisation_id=self.organisation_id,
            interaction_id=self.interaction_id,
        )
        origin = await _transcript_origin(interaction)
        rows = await call_transcript_repository.for_interaction(interaction)
        for row in rows:
            row.text = await get_transcript_text(transcript=row)  # type: ignore[attr-defined]
            payload = await get_transcript_payload(transcript=row)
            row.turns = turns_from_payload(payload, origin=origin)  # type: ignore[attr-defined]

        return rows


async def _transcript_origin(interaction) -> float | None:
    """Turn times count from the recording's start, so a turn can seek the audio."""

    from apps.interactions.models import CallRecording

    recording = (
        await CallRecording.objects.filter(interaction=interaction)
        .exclude(started_at=None)
        .order_by("started_at")
        .afirst()
    )

    start = recording.started_at if recording else interaction.started_at

    return start.timestamp() if start else None


async def get_recording_playback(*, organisation_id, interaction_id, recording_id):
    from apps.interactions.models import CallRecording
    from apps.interactions.services.transcripts.artifacts import (
        mark_recording_available,
        presign_recording_url,
    )

    interaction = await authorised_interaction(
        organisation_id=organisation_id, interaction_id=interaction_id
    )
    recording = await CallRecording.objects.filter(
        organisation_id=organisation_id,
        interaction=interaction,
        id=recording_id,
    ).afirst()
    if recording is None:
        raise Http404

    if recording.status == CallRecording.Status.PENDING:
        await mark_recording_available(interaction=interaction, verify_object=True)
        await recording.arefresh_from_db()

    url = await presign_recording_url(recording=recording)
    if not url:
        raise HttpError(404, "Recording is not available for playback yet.")

    return {
        "recording_id": recording.id,
        "url": url,
        "expires_in": 900,
        "content_type": "audio/ogg",
    }


async def get_interaction_summary(*, organisation_id, interaction_id):
    """The newest summary, or an empty ``pending`` one while it is being written."""

    interaction = await authorised_interaction(
        organisation_id=organisation_id, interaction_id=interaction_id
    )
    summary = await (
        InteractionSummary.objects.filter(interaction=interaction)
        .order_by("-version")
        .afirst()
    )

    usage = {}

    if isinstance(interaction.metadata, dict):
        raw = interaction.metadata.get("session_usage")
        if isinstance(raw, dict):
            usage = raw

    if summary is None:
        return {
            "interaction_id": interaction.id,
            "version": 0,
            "status": "pending",
            "review_status": "draft",
            "summary": "",
            "executive_summary": "",
            "primary_intent": "",
            "issue_category": "",
            "disposition_draft": "",
            "structured_outcome": {},
            "model_name": "",
            "ai_enrichment_status": interaction.ai_enrichment_status,
            "session_usage": usage,
        }

    return {
        "interaction_id": interaction.id,
        "version": summary.version,
        "status": summary.status,
        "review_status": summary.review_status,
        "summary": summary.summary or "",
        "executive_summary": summary.executive_summary or summary.summary or "",
        "primary_intent": summary.primary_intent or "",
        "issue_category": summary.issue_category or "",
        "disposition_draft": summary.disposition_draft or "",
        "structured_outcome": summary.structured_outcome or {},
        "model_name": summary.model_name or "",
        "ai_enrichment_status": interaction.ai_enrichment_status,
        "session_usage": usage,
    }


class GetRecordingPlaybackService(BaseService):
    def __init__(self, *, organisation_id, interaction_id, recording_id):
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id
        self.recording_id = recording_id

    async def process(self, *args: Any, **kwargs: Any):
        return await get_recording_playback(
            organisation_id=self.organisation_id,
            interaction_id=self.interaction_id,
            recording_id=self.recording_id,
        )


class GetInteractionSummaryService(BaseService):
    def __init__(self, *, organisation_id, interaction_id):
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id

    async def process(self, *args: Any, **kwargs: Any):
        return await get_interaction_summary(
            organisation_id=self.organisation_id,
            interaction_id=self.interaction_id,
        )


async def review_summary(*, organisation_id, interaction_id, version: int, user_id):
    if version < 1:
        raise HttpError(422, "Summary version must be positive.")

    interaction = await authorised_interaction(
        organisation_id=organisation_id, interaction_id=interaction_id
    )
    summary = await interaction_summary_repository.for_version(
        interaction=interaction, version=version
    )
    if summary is None:
        raise Http404

    summary.status = InteractionSummary.Status.REVIEWED
    summary.reviewed_by_id = user_id
    summary.reviewed_at = timezone.now()
    await summary.asave(
        update_fields=["status", "reviewed_by", "reviewed_at", "updated_at"]
    )

    return summary


class ReviewSummaryService(BaseService):
    def __init__(self, *, organisation_id, interaction_id, version: int, user_id):
        self.organisation_id = organisation_id
        self.interaction_id = interaction_id
        self.version = version
        self.user_id = user_id

    async def process(self, *args: Any, **kwargs: Any):
        return await review_summary(
            organisation_id=self.organisation_id,
            interaction_id=self.interaction_id,
            version=self.version,
            user_id=self.user_id,
        )
