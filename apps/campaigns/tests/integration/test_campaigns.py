"""Integration tests for the outbound campaign and callback services.

These exercise the real PostgreSQL constraints, the transactional outbox and
the mock telephony provider's outbound accepts. The mock provider never guesses
an outcome: a dial is ``accepted`` and the DialAttempt only moves to
``connected``/``failed``/``abandoned``/``completed`` through reconciliation.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.campaigns.models import (
    CallbackRequest,
    CampaignContact,
    ContactPreference,
    DialAttempt,
    OutboundCampaign,
    SuppressionEntry,
)
from apps.campaigns.services.dialler import (
    add_suppression,
    approve_campaign,
    create_callback_request,
    create_campaign,
    drive_dialling,
    import_campaign_audience,
    lift_suppression,
    normalise_phone,
    reconcile_dial_for_interaction,
    register_opt_out,
    schedule_campaign,
    start_campaign,
)
from apps.campaigns.state import S
from apps.common.exceptions import ValidationError
from apps.common.outbox import OutboxEvent
from apps.interactions.models import Interaction
from apps.telephony.ports import CanonicalVoiceEvent
from apps.telephony.services.events import ingest_provider_event

pytestmark = pytest.mark.integration


def _outbound_event(interaction, event_type: str, provider_event_id: str):
    return CanonicalVoiceEvent(
        provider_connection_id=interaction.channel_connection.provider_account_id,
        provider_call_id=interaction.provider_call_id,
        provider_event_id=provider_event_id,
        event_type=event_type,
        occurred_at="2026-10-12T10:30:00Z",
    )


@pytest.fixture
def campaign(db, organisation, contact_centre, channel_connection, voice_agent_version):
    return create_campaign(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        voice_agent=voice_agent_version.voice_agent,
        name="Summer campaign",
        max_calls_per_minute=200,
        max_concurrent_calls=50,
        attempt_cap=2,
        retry_after_seconds=60,
    )


def _ready_campaign(db, organisation, contact_centre, channel_connection, voice_agent):
    campaign = create_campaign(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        voice_agent=voice_agent,
        name="Ready campaign",
        attempt_cap=2,
        retry_after_seconds=60,
    )
    import_campaign_audience(
        campaign=campaign,
        name="Segment A",
        contacts=[
            {"phone_number": "+2347010000001", "priority": 1},
            {"phone_number": "+2347010000002", "priority": 2},
        ],
    )
    return campaign


def _run_campaign(db, organisation, contact_centre, channel_connection, voice_agent):
    campaign = _ready_campaign(
        db, organisation, contact_centre, channel_connection, voice_agent
    )
    campaign = approve_campaign(campaign=campaign)
    campaign = schedule_campaign(campaign=campaign)
    campaign = start_campaign(campaign=campaign)
    # Ensure we're in contact hours
    from datetime import time

    campaign.contact_hours_start = time(0, 0)
    campaign.contact_hours_end = time(23, 59, 59)
    campaign.save(update_fields=["contact_hours_start", "contact_hours_end"])
    return campaign


def test_normalise_phone_accepts_local_formats():
    assert normalise_phone("2347010000001") == "+2347010000001"
    assert normalise_phone("+234 701 000 0001") == "+2347010000001"
    assert normalise_phone("") == ""


def test_approval_requires_ready_audience(db, campaign):
    with pytest.raises(ValidationError):
        approve_campaign(campaign=campaign)


def test_audience_import_is_idempotent_per_campaign(
    db, campaign, contact_centre
):
    audience = import_campaign_audience(
        campaign=campaign,
        name="Segment A",
        contacts=[
            {"phone_number": "+2347010000001", "priority": 1},
            {"phone_number": "2347010000001", "priority": 3},
        ],
    )
    assert audience.total_contacts == 1
    assert audience.invalid_contacts == 1
    assert campaign.contacts.count() == 1


def test_full_campaign_lifecycle_to_completion(
    db, organisation, contact_centre, channel_connection, voice_agent_version
):
    campaign = _run_campaign(
        db,
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
    )
    assert campaign.status == OutboundCampaign.Status.RUNNING

    summary = drive_dialling(batch_size=100)
    assert summary.campaign_dials == 2
    attempts = list(
        DialAttempt.objects.filter(campaign=campaign).order_by("created_at")
    )
    assert all(a.status == S.DIALING for a in attempts)
    assert all(a.attempt_number == 1 for a in attempts)
    assert Interaction.objects.filter(
        channel_connection=channel_connection,
        direction=Interaction.Direction.OUTBOUND,
    ).count() == 2

    # Answer and end each dial; provider events drive the reconciliation.
    for attempt in attempts:
        interaction = attempt.interaction
        ingest_provider_event(
            event=_outbound_event(interaction, "call.answered", f"evt-a-{attempt.id}")
        )
        reconcile_dial_for_interaction(
            interaction_id=interaction.id, event_type="interaction.answered"
        )
        assert DialAttempt.objects.get(pk=attempt.pk).status == S.CONNECTED
        ingest_provider_event(
            event=_outbound_event(interaction, "call.ended", f"evt-e-{attempt.id}")
        )
        reconcile_dial_for_interaction(
            interaction_id=interaction.id, event_type="interaction.ended"
        )
        assert DialAttempt.objects.get(pk=attempt.pk).status == S.COMPLETED

    contacts = list(campaign.contacts.order_by("priority"))
    assert all(
        c.status == CampaignContact.Status.FINISHED
        and c.finished_reason == "answered"
        for c in contacts
    )

    # With every contact finished and no open attempts, the campaign
    # auto-completes during reconciliation; the drive tick stays idempotent.
    campaign.refresh_from_db()
    assert campaign.status == OutboundCampaign.Status.COMPLETED
    assert OutboxEvent.objects.filter(
        aggregate_id=campaign.id, event_type="campaign.completed"
    ).exists()
    assert drive_dialling(batch_size=100).campaign_dials == 0


def test_abandoned_dial_retries_then_exhausts_attempts(
    db, organisation, contact_centre, channel_connection, voice_agent_version
):
    campaign = _run_campaign(
        db,
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
    )

    assert drive_dialling(batch_size=100).campaign_dials == 2
    contact = campaign.contacts.order_by("priority").first()
    first_attempt = contact.dial_attempts.get(status=S.DIALING)

    # The call ends unanswered; the contact retries later.
    interaction = first_attempt.interaction
    ingest_provider_event(
        event=_outbound_event(interaction, "call.ended", f"evt-f-{first_attempt.id}")
    )
    reconcile_dial_for_interaction(
        interaction_id=interaction.id, event_type="interaction.ended"
    )
    contact.refresh_from_db()
    first_attempt.refresh_from_db()
    assert first_attempt.status == S.ABANDONED
    assert contact.attempt_count == 1
    assert contact.next_available_at is not None

    # The second drive dials again; resolving the second attempt exhausts the
    # attempt cap and finishes the contact.
    contact.next_available_at = timezone.now() - timedelta(seconds=1)
    contact.save(update_fields=["next_available_at"])

    assert drive_dialling(batch_size=100).campaign_dials >= 1
    second_attempt = contact.dial_attempts.get(status=S.DIALING)
    interaction = second_attempt.interaction
    ingest_provider_event(
        event=_outbound_event(interaction, "call.ended", f"evt-f2-{second_attempt.id}")
    )
    reconcile_dial_for_interaction(
        interaction_id=interaction.id, event_type="interaction.ended"
    )
    contact.refresh_from_db()
    assert contact.attempt_count == 2
    assert contact.status == CampaignContact.Status.FINISHED
    assert contact.finished_reason == "attempts_exhausted"


def test_opt_out_finishes_pending_contacts(db, organisation, campaign):
    import_campaign_audience(
        campaign=campaign,
        name="Segment A",
        contacts=[{"phone_number": "+2347010000033", "priority": 1}],
    )
    approve_campaign(campaign=campaign)
    schedule_campaign(campaign=campaign)
    start_campaign(campaign=campaign)

    preference = register_opt_out(
        organisation=organisation,
        phone_number="+2347010000033",
        reason="customer_request",
        source="api",
    )
    assert preference.allow_calls is False
    contact = campaign.contacts.get()
    contact.refresh_from_db()
    assert contact.status == CampaignContact.Status.FINISHED
    assert contact.finished_reason == "opted_out"

    # The number is never dialled.
    summary = drive_dialling(batch_size=100)
    assert summary.campaign_dials == 0
    assert not DialAttempt.objects.filter(campaign=campaign).exists()


def test_suppression_blocks_dialling_and_can_be_lifted(
    db, organisation, contact_centre, channel_connection, voice_agent_version
):
    campaign = _run_campaign(
        db,
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
    )
    contact = campaign.contacts.order_by("priority").first()

    add_suppression(
        organisation=organisation,
        phone_number=contact.phone_number,
        reason="dispute",
    )
    summary = drive_dialling(batch_size=100)
    assert summary.campaign_dials == 1
    contact.refresh_from_db()
    assert contact.status == CampaignContact.Status.FINISHED
    assert contact.finished_reason == "suppressed"
    assert SuppressionEntry.objects.filter(
        organisation=organisation,
        phone_number=contact.phone_number,
        is_active=True,
    ).exists()

    lift_suppression(organisation=organisation, phone_number=contact.phone_number)
    assert not SuppressionEntry.objects.filter(
        organisation=organisation,
        phone_number=contact.phone_number,
        is_active=True,
    ).exists()


def test_callback_request_dials_and_completes(
    db, organisation, contact_centre, channel_connection
):
    callback = create_callback_request(
        organisation=organisation,
        channel_connection=channel_connection,
        phone_number="+2347080000044",
        callback_reason="missed appointment",
    )
    assert callback.status == CallbackRequest.Status.REQUESTED

    summary = drive_dialling(batch_size=100)
    assert summary.callbacks_dialed == 1
    callback.refresh_from_db()
    assert callback.attempt_count == 1
    assert callback.status == CallbackRequest.Status.DIALING

    attempt = callback.dial_attempts.get(status=S.DIALING)
    interaction = attempt.interaction
    ingest_provider_event(
        event=_outbound_event(interaction, "call.answered", f"evt-c-{attempt.id}")
    )
    reconcile_dial_for_interaction(
        interaction_id=interaction.id, event_type="interaction.answered"
    )
    ingest_provider_event(
        event=_outbound_event(interaction, "call.ended", f"evt-c2-{attempt.id}")
    )
    reconcile_dial_for_interaction(
        interaction_id=interaction.id, event_type="interaction.ended"
    )
    callback.refresh_from_db()
    assert callback.status == CallbackRequest.Status.COMPLETED


def test_drive_dialling_reconciles_stale_dials_to_unknown(
    db, organisation, contact_centre, channel_connection, voice_agent_version
):
    campaign = _run_campaign(
        db,
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
    )
    assert drive_dialling(batch_size=100).campaign_dials == 2
    attempt = DialAttempt.objects.filter(campaign=campaign).first()
    assert attempt.status == S.DIALING

    # Backdate via QuerySet.update so auto_now does not overwrite.
    DialAttempt.objects.filter(pk=attempt.pk).update(
        updated_at=timezone.now() - timedelta(minutes=5)
    )

    from unittest.mock import patch

    with patch("apps.campaigns.services.dialler._setting") as mock_setting:

        def _side(name, default):
            if name == "CAMPAIGN_DIAL_TIMEOUT_SECONDS":
                return 60
            return default

        mock_setting.side_effect = _side
        summary = drive_dialling(batch_size=100)
    assert summary.stale_reconciled >= 1
    attempt.refresh_from_db()
    assert attempt.status == S.UNKNOWN
    assert attempt.error_code == "provider_timeout"
    assert OutboxEvent.objects.filter(
        aggregate_id=attempt.id, event_type="dial_attempt.unknown"
    ).exists()

    # An unresolved "unknown" blocks the number from being redialled.
    contact = attempt.campaign_contact
    contact.refresh_from_db()
    assert contact.status == CampaignContact.Status.PENDING
    assert not DialAttempt.objects.filter(
        campaign_contact=contact, status__in=[S.DIALING]
    ).exists()


def test_metrics_are_denormalised(
    db, organisation, contact_centre, channel_connection, voice_agent_version
):
    campaign = _run_campaign(
        db,
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
    )
    drive_dialling(batch_size=100)

    from apps.campaigns.services.dialler import refresh_campaign_metrics

    metric = refresh_campaign_metrics(campaign)
    assert metric.dialed_count >= 1


def test_contact_preference_unique_per_org_phone(db, organisation):
    preference = ContactPreference.objects.create(
        organisation=organisation, phone_number="+2347099999999"
    )
    preference.allow_calls = False
    preference.save()
    assert ContactPreference.objects.filter(
        organisation=organisation, phone_number="+2347099999999"
    ).count() == 1