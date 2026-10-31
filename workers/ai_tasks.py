"""AI enrichment tasks.

Produces a reviewable post-call summary after an interaction completes. The
summary never blocks completion: the failed/pending state is tracked on the
interaction and surfaced to supervisors rather than retrying forever.
"""

from __future__ import annotations

import logging

from celery import shared_task
from django.utils import timezone

from apps.common.llm import LlmUnavailable, PostCallSummarizer, deterministic_summary
from apps.interactions.models import (
    Interaction,
    InteractionAssignment,
    InteractionEvent,
    InteractionSummary,
)

logger = logging.getLogger(__name__)


def _timeline(interaction: Interaction) -> list[dict]:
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
def generate_interaction_summary(interaction_id: str) -> str:
    interaction = Interaction.objects.filter(pk=interaction_id).first()
    if interaction is None:
        return "skipped: missing"
    if interaction.ai_enrichment_status == (
        Interaction.AIEnrichmentStatus.NOT_APPLICABLE
    ):
        return "skipped: not_applicable"

    has_human_handoff = InteractionAssignment.objects.filter(
        interaction=interaction, status=InteractionAssignment.Status.ACCEPTED
    ).exists()

    summarizer = PostCallSummarizer()
    try:
        result = summarizer.summarize(
            organisation_id=interaction.organisation_id,
            timeline=_timeline(interaction),
            direction=interaction.direction,
            disposition_code=interaction.disposition_code,
            disposition_notes="",
            has_human_handoff=has_human_handoff,
        )
    except LlmUnavailable:
        result = deterministic_summary(
            direction=interaction.direction,
            disposition_code=interaction.disposition_code,
            duration_seconds=_duration_seconds(interaction),
            has_human_handoff=has_human_handoff,
        )

    summary, created = InteractionSummary.objects.update_or_create(
        interaction=interaction,
        version=1,
        defaults={
            "organisation": interaction.organisation,
            "status": InteractionSummary.Status.COMPLETED,
            "summary": result.summary,
            "structured_outcome": result.structured_outcome,
            "model_name": result.model_name,
            "prompt_version": result.prompt_version,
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
    return summary.summary


@shared_task
def mark_summary_failed(interaction_id: str) -> None:
    Interaction.objects.filter(pk=interaction_id).update(
        ai_enrichment_status=Interaction.AIEnrichmentStatus.FAILED,
        updated_at=timezone.now(),
    )