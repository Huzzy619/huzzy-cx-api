from __future__ import annotations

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

    def for_organisation(self, organisation_id, status: str | None = None):
        qs = self.filter(
            organisation_id=organisation_id,
            related_objects=["queue", "customer"],
        )
        if status:
            qs = qs.filter(status=status)
        return list(qs.order_by("-created_at")[:100])

    def in_organisation(self, *, organisation_id, interaction_id) -> Interaction | None:
        return (
            self.filter(
                organisation_id=organisation_id,
                id=interaction_id,
                related_objects=["queue", "customer"],
            ).first()
        )


class InteractionEventRepository(BaseRepository[InteractionEvent]):
    model = InteractionEvent


class InteractionAssignmentRepository(BaseRepository[InteractionAssignment]):
    model = InteractionAssignment

    def for_interaction(self, *, interaction, assignment_id):
        return (
            self.filter(
                id=assignment_id,
                interaction=interaction,
                related_objects=["agent"],
            ).first()
        )


class InteractionSummaryRepository(BaseRepository[InteractionSummary]):
    model = InteractionSummary

    def for_version(self, *, interaction, version: int) -> InteractionSummary | None:
        return self.filter_first(interaction=interaction, version=version)


class CallRecordingRepository(BaseRepository[CallRecording]):
    model = CallRecording

    def for_interaction(self, interaction) -> list[CallRecording]:
        return list(self.filter(interaction=interaction).order_by("-created_at"))


class CallTranscriptRepository(BaseRepository[CallTranscript]):
    model = CallTranscript

    def for_interaction(self, interaction) -> list[CallTranscript]:
        return list(self.filter(interaction=interaction).order_by("-created_at"))


interaction_repository = InteractionRepository()
interaction_event_repository = InteractionEventRepository()
interaction_assignment_repository = InteractionAssignmentRepository()
interaction_summary_repository = InteractionSummaryRepository()
call_recording_repository = CallRecordingRepository()
call_transcript_repository = CallTranscriptRepository()
