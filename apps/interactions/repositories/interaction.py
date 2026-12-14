from django.db.models import Q

from apps.common.base_repository import BaseRepository
from apps.interactions.models import (
    CallRecording,
    CallTranscript,
    Interaction,
    InteractionAssignment,
    InteractionEvent,
    InteractionSummary,
)


class InteractionRepository(BaseRepository[Interaction]):
    model = Interaction

    async def for_organisation(
        self,
        organisation_id,
        status: str | None = None,
        customer_id=None,
        *,
        view: str | None = None,
        membership_id=None,
        q: str | None = None,
        channel: str | None = None,
        started_from=None,
        started_to=None,
    ):
        qs = self.filter(
            organisation_id=organisation_id,
            related_objects=["queue", "customer"],
        )
        if status:
            qs = qs.filter(status=status)
        if customer_id:
            qs = qs.filter(customer_id=customer_id)
        if channel:
            qs = qs.filter(channel=channel)
        if started_from:
            qs = qs.filter(created_at__gte=started_from)
        if started_to:
            qs = qs.filter(created_at__lt=started_to)
        if q and q.strip():
            # Customer name or reference, or the exact phone (mobile search, M05).
            term = q.strip()[:100]
            qs = qs.filter(
                Q(customer__display_name__icontains=term)
                | Q(customer__external_reference__icontains=term)
                | Q(customer__identifiers__normalized_value=term)
            ).distinct()
        # A person took the conversation: an accepted (or since ended) assignment.
        handled = (
            InteractionAssignment.Status.ACCEPTED,
            InteractionAssignment.Status.ENDED,
        )
        if view == "mine":
            qs = qs.filter(
                assignments__agent__membership_id=membership_id,
                assignments__status__in=handled,
            ).distinct()
        elif view == "escalated":
            qs = qs.filter(assignments__status__in=handled).distinct()
        elif view == "simulations":
            qs = qs.filter(is_simulation=True)
        # Return the queryset, not a sliced list: the page envelope counts and pages it.
        # Slicing here capped `count` at 100 and made page 2 unreachable.
        return qs.order_by("-created_at")

    async def handled_by(self, *, interaction_id, membership_id) -> bool:
        """Whether this member took the conversation (the "mine" rule)."""

        return await self.filter(
            id=interaction_id,
            assignments__agent__membership_id=membership_id,
            assignments__status__in=(
                InteractionAssignment.Status.ACCEPTED,
                InteractionAssignment.Status.ENDED,
            ),
        ).aexists()

    async def in_organisation(
        self, *, organisation_id, interaction_id
    ) -> Interaction | None:
        return await self.afilter_first(
            organisation_id=organisation_id,
            id=interaction_id,
            related_objects=["queue", "customer"],
        )


class InteractionEventRepository(BaseRepository[InteractionEvent]):
    model = InteractionEvent


class InteractionAssignmentRepository(BaseRepository[InteractionAssignment]):
    model = InteractionAssignment

    async def for_interaction(self, *, interaction, assignment_id):
        return await self.afilter_first(
            id=assignment_id,
            interaction=interaction,
            related_objects=["agent"],
        )


class InteractionSummaryRepository(BaseRepository[InteractionSummary]):
    model = InteractionSummary

    async def for_version(
        self, *, interaction, version: int
    ) -> InteractionSummary | None:
        return await self.afilter_first(interaction=interaction, version=version)

    async def latest_texts(self, interaction_id) -> tuple[str, str] | None:
        """``(executive_summary, summary)`` of the newest version, if any."""

        return await (
            self.filter(interaction_id=interaction_id)
            .order_by("-version")
            .values_list("executive_summary", "summary")
            .afirst()
        )


class CallRecordingRepository(BaseRepository[CallRecording]):
    model = CallRecording

    async def for_interaction(self, interaction) -> list[CallRecording]:
        qs = self.filter(interaction=interaction).order_by("-created_at")
        return [row async for row in qs]


class CallTranscriptRepository(BaseRepository[CallTranscript]):
    model = CallTranscript

    async def for_interaction(self, interaction) -> list[CallTranscript]:
        qs = self.filter(interaction=interaction).order_by("-created_at")
        return [row async for row in qs]


interaction_repository = InteractionRepository()
interaction_event_repository = InteractionEventRepository()
interaction_assignment_repository = InteractionAssignmentRepository()
interaction_summary_repository = InteractionSummaryRepository()
call_recording_repository = CallRecordingRepository()
call_transcript_repository = CallTranscriptRepository()
