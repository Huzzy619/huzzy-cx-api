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


class InteractionEventRepository(BaseRepository[InteractionEvent]):
    model = InteractionEvent


class InteractionAssignmentRepository(BaseRepository[InteractionAssignment]):
    model = InteractionAssignment


class InteractionSummaryRepository(BaseRepository[InteractionSummary]):
    model = InteractionSummary


class CallRecordingRepository(BaseRepository[CallRecording]):
    model = CallRecording


class CallTranscriptRepository(BaseRepository[CallTranscript]):
    model = CallTranscript


interaction_repository = InteractionRepository()
interaction_event_repository = InteractionEventRepository()
interaction_assignment_repository = InteractionAssignmentRepository()
interaction_summary_repository = InteractionSummaryRepository()
call_recording_repository = CallRecordingRepository()
call_transcript_repository = CallTranscriptRepository()
