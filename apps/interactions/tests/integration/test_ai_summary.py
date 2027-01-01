"""Integration tests for post-call AI summary generation."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone

from apps.ai_core import deterministic_summary
from apps.interactions.models import (
    CallTranscript,
    Interaction,
    InteractionEvent,
    InteractionSummary,
)
from testkit import factories
from workers.ai_tasks import generate_interaction_summary

pytestmark = pytest.mark.integration


def _ended_interaction(db, organisation, contact_centre, channel_connection):
    interaction = factories.InteractionFactory(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        status=Interaction.Status.ENDED,
        direction=Interaction.Direction.INBOUND,
        disposition_code="resolved",
        ai_enrichment_status=Interaction.AIEnrichmentStatus.PENDING,
    )

    InteractionEvent.objects.create(
        organisation=organisation,
        interaction=interaction,
        source=InteractionEvent.Source.PROVIDER,
        source_scope="test-account",
        source_event_id="evt-summary-1",
        event_type="call.started",
        payload={"status": "started"},
    )

    InteractionEvent.objects.create(
        organisation=organisation,
        interaction=interaction,
        source=InteractionEvent.Source.PROVIDER,
        source_scope="test-account",
        source_event_id="evt-summary-2",
        event_type="call.ended",
        payload={"status": "ended"},
    )

    return interaction


def test_generates_deterministic_summary_when_no_ai_configured(
    db, organisation, contact_centre, channel_connection
):
    interaction = _ended_interaction(
        db, organisation, contact_centre, channel_connection
    )

    result = generate_interaction_summary(str(interaction.id))

    assert "resolved" in result
    summary = InteractionSummary.objects.get(interaction=interaction, version=1)
    assert summary.status == InteractionSummary.Status.COMPLETED
    assert summary.model_name == "none"
    assert summary.prompt_version == "deterministic-v1"
    assert summary.structured_outcome["sentiment"] == "neutral"

    interaction.refresh_from_db()
    assert interaction.ai_enrichment_status == Interaction.AIEnrichmentStatus.COMPLETED


def test_summary_is_idempotent(db, organisation, contact_centre, channel_connection):
    interaction = _ended_interaction(
        db, organisation, contact_centre, channel_connection
    )
    generate_interaction_summary(str(interaction.id))
    generate_interaction_summary(str(interaction.id))

    assert InteractionSummary.objects.filter(interaction=interaction).count() == 1


def test_skips_not_applicable(db, organisation, contact_centre, channel_connection):
    interaction = factories.InteractionFactory(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        status=Interaction.Status.COMPLETED,
        ai_enrichment_status=Interaction.AIEnrichmentStatus.NOT_APPLICABLE,
    )

    result = generate_interaction_summary(str(interaction.id))
    assert result == "skipped: not_applicable"
    assert not InteractionSummary.objects.filter(interaction=interaction).exists()


def test_deterministic_fallback_shape():
    result = deterministic_summary(
        direction="inbound",
        disposition_code="callback_requested",
        duration_seconds=42,
        has_human_handoff=True,
    )

    assert "callback_requested" in result.summary
    assert result.structured_outcome["needs_followup"] is True
    assert result.structured_outcome["needs_followup"] is True
    assert result.structured_outcome["needs_followup"] is True


@pytest.mark.parametrize(
    ("ended_ago", "stored", "waits"),
    [
        (timedelta(seconds=5), False, True),
        (timedelta(seconds=5), True, False),
        (timedelta(minutes=5), False, False),
    ],
)
def test_summary_waits_for_the_voice_transcript(
    db, organisation, contact_centre, channel_connection, ended_ago, stored, waits
):
    interaction = _ended_interaction(
        db, organisation, contact_centre, channel_connection
    )
    interaction.ended_at = timezone.now() - ended_ago
    interaction.save(update_fields=["ended_at"])
    factories.VoiceSessionFactory(organisation=organisation, interaction=interaction)

    if stored:
        CallTranscript.objects.create(
            organisation=organisation, interaction=interaction, storage_key=""
        )

    with patch.object(generate_interaction_summary, "apply_async") as again:
        generate_interaction_summary(str(interaction.id))

    assert again.called is waits
    assert (
        InteractionSummary.objects.filter(interaction=interaction).exists() is not waits
    )


def test_summary_stops_waiting_when_no_transcript_ever_comes(
    db, organisation, contact_centre, channel_connection
):
    interaction = _ended_interaction(
        db, organisation, contact_centre, channel_connection
    )
    interaction.ended_at = timezone.now()
    interaction.save(update_fields=["ended_at"])
    factories.VoiceSessionFactory(organisation=organisation, interaction=interaction)

    # Queued tasks run at once in tests, so this goes through every wait.
    generate_interaction_summary(str(interaction.id))

    assert InteractionSummary.objects.filter(interaction=interaction).exists()
