"""Integration tests for the outbound campaign and callback services.

These exercise the real PostgreSQL constraints, the transactional outbox and
the mock telephony provider's outbound accepts. The mock provider never guesses
an outcome: a dial is ``accepted`` and the DialAttempt only moves to
``connected``/``failed``/``abandoned``/``completed`` through reconciliation.
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from asgiref.sync import async_to_sync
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
    campaign_metric,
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
from apps.telephony.ports import CanonicalVoiceEvent, OutboundCallResult
from apps.telephony.services.events import ingest_provider_event

pytestmark = pytest.mark.integration


async def _outbound_event(attempt_id, event_type: str, provider_event_id: str):
    interaction = await Interaction.objects.select_related("channel_connection").aget(
        dial_attempts__id=attempt_id
    )
    return CanonicalVoiceEvent(
        provider_connection_id=interaction.channel_connection.provider_account_id,
        provider_call_id=interaction.provider_call_id,
        provider_event_id=provider_event_id,
        event_type=event_type,
        occurred_at="2026-10-12T10:30:00Z",
    )


async def _resolve(attempt, event_type: str, interaction_event: str, event_id: str):
    await ingest_provider_event(
        event=await _outbound_event(attempt.id, event_type, event_id)
    )
    await reconcile_dial_for_interaction(
        interaction_id=attempt.interaction_id, event_type=interaction_event
    )


@pytest.fixture
def campaign(db, organisation, contact_centre, channel_connection, voice_agent_version):
    return async_to_sync(create_campaign)(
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


async def _run_campaign(organisation, contact_centre, channel_connection, voice_agent):
    from datetime import time

    campaign = await create_campaign(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        voice_agent=voice_agent,
        name="Ready campaign",
        attempt_cap=2,
        retry_after_seconds=60,
    )
    await import_campaign_audience(
        campaign=campaign,
        name="Segment A",
        contacts=[
            {"phone_number": "+2347010000001", "priority": 1},
            {"phone_number": "+2347010000002", "priority": 2},
        ],
    )
    campaign = await approve_campaign(campaign=campaign)
    campaign = await schedule_campaign(campaign=campaign)
    campaign = await start_campaign(campaign=campaign)
    # Ensure we're in contact hours
    campaign.contact_hours_start = time(0, 0)
    campaign.contact_hours_end = time(23, 59, 59)
    await campaign.asave(update_fields=["contact_hours_start", "contact_hours_end"])
    return campaign


async def _first_contact(campaign):
    return (
        await CampaignContact.objects.filter(campaign=campaign)
        .order_by("priority")
        .afirst()
    )


def test_normalise_phone_accepts_local_formats():
    assert normalise_phone("2347010000001") == "+2347010000001"
    assert normalise_phone("+234 701 000 0001") == "+2347010000001"
    assert normalise_phone("") == ""


async def test_approval_requires_ready_audience(db, campaign):
    with pytest.raises(ValidationError):
        await approve_campaign(campaign=campaign)


async def test_audience_import_is_idempotent_per_campaign(db, campaign, contact_centre):
    audience = await import_campaign_audience(
        campaign=campaign,
        name="Segment A",
        contacts=[
            {"phone_number": "+2347010000001", "priority": 1},
            {"phone_number": "2347010000001", "priority": 3},
        ],
    )
    assert audience.total_contacts == 1
    assert audience.invalid_contacts == 1
    assert await CampaignContact.objects.filter(campaign=campaign).acount() == 1


async def test_full_campaign_lifecycle_to_completion(
    db, organisation, contact_centre, channel_connection, voice_agent_version
):
    campaign = await _run_campaign(
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
    )
    assert campaign.status == OutboundCampaign.Status.RUNNING

    summary = await drive_dialling(batch_size=100)
    assert summary.campaign_dials == 2
    attempts = [
        attempt
        async for attempt in DialAttempt.objects.filter(campaign=campaign).order_by(
            "created_at"
        )
    ]
    assert all(a.status == S.DIALING for a in attempts)
    assert all(a.attempt_number == 1 for a in attempts)
    assert (
        await Interaction.objects.filter(
            channel_connection=channel_connection,
            direction=Interaction.Direction.OUTBOUND,
        ).acount()
        == 2
    )

    # Answer and end each dial; provider events drive the reconciliation.
    for attempt in attempts:
        await _resolve(
            attempt, "call.answered", "interaction.answered", f"evt-a-{attempt.id}"
        )
        assert (await DialAttempt.objects.aget(pk=attempt.pk)).status == S.CONNECTED
        await _resolve(
            attempt, "call.ended", "interaction.ended", f"evt-e-{attempt.id}"
        )
        assert (await DialAttempt.objects.aget(pk=attempt.pk)).status == S.COMPLETED

    contacts = [
        contact async for contact in CampaignContact.objects.filter(campaign=campaign)
    ]
    assert all(
        c.status == CampaignContact.Status.FINISHED and c.finished_reason == "answered"
        for c in contacts
    )

    # With every contact finished and no open attempts, the campaign
    # auto-completes during reconciliation; the drive tick stays idempotent.
    await campaign.arefresh_from_db()
    assert campaign.status == OutboundCampaign.Status.COMPLETED
    assert await OutboxEvent.objects.filter(
        aggregate_id=campaign.id, event_type="campaign.completed"
    ).aexists()
    assert (await drive_dialling(batch_size=100)).campaign_dials == 0


async def test_abandoned_dial_retries_then_exhausts_attempts(
    db, organisation, contact_centre, channel_connection, voice_agent_version
):
    campaign = await _run_campaign(
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
    )

    assert (await drive_dialling(batch_size=100)).campaign_dials == 2
    contact = await _first_contact(campaign)
    first_attempt = await DialAttempt.objects.aget(
        campaign_contact=contact, status=S.DIALING
    )

    # The call ends unanswered; the contact retries later.
    await _resolve(
        first_attempt, "call.ended", "interaction.ended", f"evt-f-{first_attempt.id}"
    )
    await contact.arefresh_from_db()
    await first_attempt.arefresh_from_db()
    assert first_attempt.status == S.ABANDONED
    assert contact.attempt_count == 1
    assert contact.next_available_at is not None

    # The second drive dials again; resolving the second attempt exhausts the
    # attempt cap and finishes the contact.
    contact.next_available_at = timezone.now() - timedelta(seconds=1)
    await contact.asave(update_fields=["next_available_at"])

    assert (await drive_dialling(batch_size=100)).campaign_dials >= 1
    second_attempt = await DialAttempt.objects.aget(
        campaign_contact=contact, status=S.DIALING
    )
    await _resolve(
        second_attempt,
        "call.ended",
        "interaction.ended",
        f"evt-f2-{second_attempt.id}",
    )
    await contact.arefresh_from_db()
    assert contact.attempt_count == 2
    assert contact.status == CampaignContact.Status.FINISHED
    assert contact.finished_reason == "attempts_exhausted"


async def test_opt_out_finishes_pending_contacts(db, organisation, campaign):
    await import_campaign_audience(
        campaign=campaign,
        name="Segment A",
        contacts=[{"phone_number": "+2347010000033", "priority": 1}],
    )
    await approve_campaign(campaign=campaign)
    await schedule_campaign(campaign=campaign)
    await start_campaign(campaign=campaign)

    preference = await register_opt_out(
        organisation=organisation,
        phone_number="+2347010000033",
        reason="customer_request",
        source="api",
    )
    assert preference.allow_calls is False
    contact = await CampaignContact.objects.aget(campaign=campaign)
    assert contact.status == CampaignContact.Status.FINISHED
    assert contact.finished_reason == "opted_out"

    # The number is never dialled.
    summary = await drive_dialling(batch_size=100)
    assert summary.campaign_dials == 0
    assert not await DialAttempt.objects.filter(campaign=campaign).aexists()


async def test_suppression_blocks_dialling_and_can_be_lifted(
    db, organisation, contact_centre, channel_connection, voice_agent_version
):
    campaign = await _run_campaign(
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
    )
    contact = await _first_contact(campaign)

    await add_suppression(
        organisation=organisation,
        phone_number=contact.phone_number,
        reason="dispute",
    )
    summary = await drive_dialling(batch_size=100)
    assert summary.campaign_dials == 1
    await contact.arefresh_from_db()
    assert contact.status == CampaignContact.Status.FINISHED
    assert contact.finished_reason == "suppressed"
    assert await SuppressionEntry.objects.filter(
        organisation=organisation,
        phone_number=contact.phone_number,
        is_active=True,
    ).aexists()

    await lift_suppression(organisation=organisation, phone_number=contact.phone_number)
    assert not await SuppressionEntry.objects.filter(
        organisation=organisation,
        phone_number=contact.phone_number,
        is_active=True,
    ).aexists()


async def test_callback_request_dials_and_completes(
    db, organisation, contact_centre, channel_connection
):
    callback = await create_callback_request(
        organisation=organisation,
        channel_connection=channel_connection,
        phone_number="+2347080000044",
        callback_reason="missed appointment",
    )
    assert callback.status == CallbackRequest.Status.REQUESTED

    summary = await drive_dialling(batch_size=100)
    assert summary.callbacks_dialed == 1
    await callback.arefresh_from_db()
    assert callback.attempt_count == 1
    assert callback.status == CallbackRequest.Status.DIALING

    attempt = await DialAttempt.objects.aget(
        callback_request=callback, status=S.DIALING
    )
    await _resolve(
        attempt, "call.answered", "interaction.answered", f"evt-c-{attempt.id}"
    )
    await _resolve(attempt, "call.ended", "interaction.ended", f"evt-c2-{attempt.id}")
    await callback.arefresh_from_db()
    assert callback.status == CallbackRequest.Status.COMPLETED


async def test_drive_dialling_reconciles_stale_dials_to_unknown(
    db, organisation, contact_centre, channel_connection, voice_agent_version
):
    campaign = await _run_campaign(
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
    )
    assert (await drive_dialling(batch_size=100)).campaign_dials == 2
    attempt = await DialAttempt.objects.filter(campaign=campaign).afirst()
    assert attempt.status == S.DIALING

    # Backdate via QuerySet.update so auto_now does not overwrite.
    await DialAttempt.objects.filter(pk=attempt.pk).aupdate(
        updated_at=timezone.now() - timedelta(minutes=5)
    )

    with patch("apps.campaigns.services.dialler._setting") as mock_setting:

        def _side(name, default):
            if name == "CAMPAIGN_DIAL_TIMEOUT_SECONDS":
                return 60
            return default

        mock_setting.side_effect = _side
        summary = await drive_dialling(batch_size=100)
    assert summary.stale_reconciled >= 1
    await attempt.arefresh_from_db()
    assert attempt.status == S.UNKNOWN
    assert attempt.error_code == "provider_timeout"
    assert await OutboxEvent.objects.filter(
        aggregate_id=attempt.id, event_type="dial_attempt.unknown"
    ).aexists()

    # An unresolved "unknown" blocks the number from being redialled.
    contact = await CampaignContact.objects.aget(pk=attempt.campaign_contact_id)
    assert contact.status == CampaignContact.Status.PENDING
    assert not await DialAttempt.objects.filter(
        campaign_contact=contact, status__in=[S.DIALING]
    ).aexists()


async def test_drive_dialling_reconciles_orphaned_reservations_to_unknown(
    db, organisation, contact_centre, channel_connection, voice_agent_version
):
    campaign = await _run_campaign(
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
    )
    contact = await _first_contact(campaign)
    # A worker reserved the dial, then died before recording the provider outcome.
    attempt = await DialAttempt.objects.acreate(
        organisation=organisation,
        campaign=campaign,
        campaign_contact=contact,
        status=S.REQUESTED,
    )
    await DialAttempt.objects.filter(pk=attempt.pk).aupdate(
        updated_at=timezone.now() - timedelta(minutes=5)
    )

    summary = await drive_dialling(batch_size=100)

    assert summary.stale_reconciled == 1
    await attempt.arefresh_from_db()
    assert attempt.status == S.UNKNOWN
    assert not await DialAttempt.objects.filter(
        campaign_contact=contact, status=S.DIALING
    ).aexists()


async def test_rejected_dial_records_a_failed_attempt(
    db, organisation, contact_centre, channel_connection, voice_agent_version
):
    campaign = await _run_campaign(
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
    )
    adapter = AsyncMock()
    adapter.place_call.return_value = OutboundCallResult(
        status="rejected", error_code="sip_trunk_missing"
    )

    with patch(
        "apps.campaigns.services.dialler._adapter_for_connection",
        return_value=adapter,
    ):
        summary = await drive_dialling(batch_size=100)

    assert summary.campaign_dials == 0
    statuses = [
        attempt.status
        async for attempt in DialAttempt.objects.filter(campaign=campaign)
    ]
    assert statuses == [S.FAILED, S.FAILED]
    contact = await _first_contact(campaign)
    assert contact.attempt_count == 1
    assert contact.status == CampaignContact.Status.PENDING


async def test_metrics_are_denormalised(
    db, organisation, contact_centre, channel_connection, voice_agent_version
):
    campaign = await _run_campaign(
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
    )
    await drive_dialling(batch_size=100)

    metric = await campaign_metric(campaign)
    assert metric.dialed_count >= 1


async def test_contact_preference_unique_per_org_phone(db, organisation):
    preference = await ContactPreference.objects.acreate(
        organisation=organisation, phone_number="+2347099999999"
    )
    preference.allow_calls = False
    await preference.asave()
    assert (
        await ContactPreference.objects.filter(
            organisation=organisation, phone_number="+2347099999999"
        ).acount()
        == 1
    )
