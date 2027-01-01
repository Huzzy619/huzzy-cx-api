"""AI enrichment tasks.

Produces a reviewable post-call summary after an interaction completes. The
summary never blocks completion: the failed/pending state is tracked on the
interaction and surfaced to supervisors rather than retrying forever.
"""

import logging
from datetime import timedelta

from asgiref.sync import async_to_sync
from django.utils import timezone

from apps.ai_core import LlmUnavailable, PostCallSummarizer, deterministic_summary
from apps.common.tasks import shared_task
from apps.interactions.models import (
    Interaction,
    InteractionAssignment,
    InteractionEvent,
    InteractionSummary,
)
from apps.interactions.origin import is_direct_call
from apps.messaging.services.text_agent.transcript import ensure_chat_transcript

logger = logging.getLogger(__name__)

# The voice worker stores the transcript when it leaves the room, some seconds
# after the call completes. Past the grace, summarise with what there is.
TRANSCRIPT_GRACE = timedelta(minutes=2)
TRANSCRIPT_RETRY_SECONDS = 10
TRANSCRIPT_MAX_WAITS = 12


def _awaiting_transcript(interaction: Interaction) -> bool:
    from apps.interactions.models import CallTranscript
    from apps.interactions.services.transcripts.human_transcript import (
        awaiting_human_transcript,
    )
    from apps.voice_agents.models import VoiceSession

    if (
        interaction.ended_at is None
        or timezone.now() - interaction.ended_at > TRANSCRIPT_GRACE
    ):
        return False

    if async_to_sync(awaiting_human_transcript)(interaction):
        return True

    return (
        VoiceSession.objects.filter(interaction=interaction).exists()
        and not CallTranscript.objects.filter(interaction=interaction).exists()
    )


def _timeline(interaction: Interaction) -> list[dict]:
    from apps.interactions.models import CallTranscript
    from apps.interactions.services.transcripts.artifacts import get_transcript_text

    transcript_row = (
        CallTranscript.objects.filter(interaction=interaction)
        .exclude(status=CallTranscript.Status.PURGED)
        .order_by("-created_at")
        .first()
    )
    if transcript_row is not None:
        text = async_to_sync(get_transcript_text)(transcript=transcript_row)
        if text.strip():
            return [
                {
                    "event_type": "transcript.line",
                    "occurred_at": None,
                    "payload": {"text": line},
                }
                for line in text.splitlines()
                if line.strip()
            ]

    events = InteractionEvent.objects.filter(interaction=interaction).order_by(
        "occurred_at", "received_at"
    )[:60]
    return [
        {
            "event_type": event.event_type,
            "occurred_at": (
                event.occurred_at.isoformat() if event.occurred_at else None
            ),
            "payload": event.payload,
        }
        for event in events
    ]


def _duration_seconds(interaction: Interaction) -> int | None:
    if interaction.answered_at and interaction.ended_at:
        delta = interaction.ended_at - interaction.answered_at
        return max(int(delta.total_seconds()), 0)
    return None


@shared_task(
    autoretry_for=(LlmUnavailable,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=5,
    acks_late=True,
    reject_on_worker_lost=True,
)
def generate_interaction_summary(interaction_id: str, waits: int = 0) -> str:
    """Summarise a finished conversation, then queue its quality grade.

    The transcript can arrive after the call ends, so the task puts itself back in
    the queue a few times before going on without it. If the model is unavailable a
    plain summary is made from the facts, so there is always one.
    """

    interaction = Interaction.objects.filter(pk=interaction_id).first()
    if interaction is None:
        return "skipped: missing"

    if interaction.ai_enrichment_status == (
        Interaction.AIEnrichmentStatus.NOT_APPLICABLE
    ):
        return "skipped: not_applicable"

    async_to_sync(ensure_chat_transcript)(interaction)

    if waits < TRANSCRIPT_MAX_WAITS and _awaiting_transcript(interaction):
        generate_interaction_summary.apply_async(
            args=[interaction_id, waits + 1], countdown=TRANSCRIPT_RETRY_SECONDS
        )
        return "waiting: transcript"

    # A direct call was never handed over: a person placed it.
    has_human_handoff = (
        not is_direct_call(interaction)
        and InteractionAssignment.objects.filter(
            interaction=interaction, status=InteractionAssignment.Status.ACCEPTED
        ).exists()
    )

    summarizer = PostCallSummarizer()

    try:
        result = async_to_sync(summarizer.summarize)(
            organisation_id=interaction.organisation_id,
            timeline=_timeline(interaction),
            direction=interaction.direction,
            disposition_code=interaction.disposition_code,
            disposition_notes="",
            has_human_handoff=has_human_handoff,
            channel=interaction.channel,
        )
    except LlmUnavailable:
        result = deterministic_summary(
            direction=interaction.direction,
            disposition_code=interaction.disposition_code,
            duration_seconds=_duration_seconds(interaction),
            has_human_handoff=has_human_handoff,
        )

    has_human = has_human_handoff
    intent = "human_handoff" if has_human else "resolve"
    disposition = interaction.disposition_code or ""
    summary, created = InteractionSummary.objects.update_or_create(
        interaction=interaction,
        version=1,
        defaults={
            "organisation": interaction.organisation,
            "status": InteractionSummary.Status.COMPLETED,
            "summary": result.summary,
            "executive_summary": result.summary,
            "primary_intent": intent,
            "issue_category": disposition or "general",
            "disposition_draft": disposition,
            "review_status": InteractionSummary.ReviewStatus.DRAFT,
            "structured_outcome": result.structured_outcome,
            "model_name": result.model_name,
            "prompt_version": result.prompt_version,
            "memory_topic": result.memory_topic,
            "memory_note": result.memory_note,
        },
    )

    if created:
        logger.info(
            "Created summary for interaction=%s model=%s",
            interaction_id,
            result.model_name,
        )

    interaction.ai_enrichment_status = Interaction.AIEnrichmentStatus.COMPLETED
    interaction.save(update_fields=["ai_enrichment_status", "updated_at"])

    from apps.common.outbox import write_outbox_event

    write_outbox_event(
        organisation=interaction.organisation,
        aggregate_type="interaction",
        aggregate_id=interaction.id,
        event_type="interaction.ai_enrichment_completed",
        payload={
            "interaction_id": str(interaction.id),
            "summary_version": 1,
            "status": "completed",
        },
        correlation_id=interaction.correlation_id,
    )

    grade_interaction_quality.delay(str(interaction.id))

    return summary.summary


class GradingRetry(RuntimeError):
    """A retryable grading failure; Celery backs off and tries again."""


@shared_task(
    autoretry_for=(GradingRetry,),
    retry_backoff=60,
    retry_jitter=True,
    max_retries=3,
    acks_late=True,
    reject_on_worker_lost=True,
)
def grade_interaction_quality(interaction_id: str) -> str:
    """Grade a finished conversation against service-v1 (INS-40a)."""

    from apps.interactions.services.postcall.grading import grade_interaction

    interaction = Interaction.objects.filter(pk=interaction_id).first()
    if interaction is None:
        return "skipped: missing"

    result = async_to_sync(grade_interaction)(
        interaction_id=interaction.id, organisation_id=interaction.organisation_id
    )
    if result["status"] == "failed" and result.get("retryable"):
        raise GradingRetry(result["reason"])

    return result["status"]


@shared_task
def diff_postcall_shadow() -> int:
    """Compare Celery summaries with Temporal shadow columns. Does not flip the flag."""

    import hashlib

    from apps.interactions.models import InteractionSummary

    mismatches = 0
    rows = InteractionSummary.objects.exclude(temporal_summary_hash="").iterator()
    for summary in rows:
        canonical = hashlib.sha256((summary.summary or "").encode()).hexdigest()
        disposition = summary.disposition_draft or ""
        drifted = canonical != summary.temporal_summary_hash or disposition != (
            summary.temporal_disposition or ""
        )
        if drifted:
            mismatches += 1
            logger.info(
                "postcall shadow drift interaction=%s",
                summary.interaction_id,
            )

    return mismatches
