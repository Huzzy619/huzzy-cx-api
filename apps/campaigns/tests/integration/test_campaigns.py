"""Integration tests for the outbound campaign and callback services.

These exercise the real PostgreSQL constraints and the transactional outbox. A
test adapter accepts each dial; the DialAttempt then only moves to
``connected``/``failed``/``abandoned``/``completed`` through reconciliation.
"""

from copy import copy
from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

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
from apps.campaigns.schemas import AudienceRead, CampaignPreviewRead
from apps.campaigns.services.board import ImportAudienceService
from apps.campaigns.services.dialling.engine import _reserve_contact_dial
from apps.campaigns.services.dialling.facade import (
    _in_contact_hours,
    add_suppression,
    approve_campaign,
    campaign_metric,
    create_callback_request,
    create_campaign,
    drive_dialling,
    import_campaign_audience,
    lift_suppression,
    normalise_phone,
    preview_campaign,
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
from apps.telephony.services.ingress.events import ingest_provider_event
from apps.voice_agents.models import VoiceAgent, VoiceAgentVersion
from testkit import factories
from testkit.telephony import AcceptingDialAdapter

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _dial_adapter(monkeypatch):
    """The dialling engine is under test here, not a provider."""

    monkeypatch.setattr(
        "apps.campaigns.services.dialling.engine._adapter_for_connection",
        lambda connection: AcceptingDialAdapter(),
    )


@pytest.fixture
def voice_agent_version(db, organisation, contact_centre):
    agent = async_to_sync(factories.VoiceAgentFactory.create)(
        organisation=organisation,
        contact_centre=contact_centre,
        status=VoiceAgent.Status.ACTIVE,
    )

    version = async_to_sync(factories.VoiceAgentVersionFactory.create)(
        voice_agent=agent,
        status=VoiceAgentVersion.Status.PUBLISHED,
        published_at=timezone.now(),
    )

    agent.active_version = version
    async_to_sync(agent.asave)(update_fields=["active_version"])

    return version


@pytest.fixture
def campaign_actor(db):
    user = async_to_sync(factories.UserFactory.create)()
    return SimpleNamespace(user_id=str(user.id))


def _consented_contact(phone_number: str, priority: int, consent_ref: str) -> dict:
    return {
        "phone_number": phone_number,
        "priority": priority,
        "consent_ref": consent_ref,
        "consent_at": timezone.now() - timedelta(days=1),
        "consent_purpose": OutboundCampaign.Purpose.SERVICE,
        "time_zone": "Africa/Lagos",
    }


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


async def _run_campaign(
    organisation, contact_centre, channel_connection, voice_agent, actor
):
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
        organisation_id=campaign.organisation_id,
        campaign_id=campaign.id,
        name="Segment A",
        consent_attested=True,
        actor=actor,
        contacts=[
            _consented_contact("+2347010000001", 1, "crm:consent-0001"),
            _consented_contact("+2347010000002", 2, "crm:consent-0002"),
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


async def test_audience_import_is_idempotent_per_campaign(
    db, campaign, campaign_actor, contact_centre
):
    audience = await import_campaign_audience(
        organisation_id=campaign.organisation_id,
        campaign_id=campaign.id,
        name="Segment A",
        consent_attested=True,
        actor=campaign_actor,
        contacts=[
            _consented_contact("+2347010000001", 1, "crm:consent-0001"),
            _consented_contact("2347010000001", 3, "crm:consent-0001"),
        ],
    )

    assert audience.total_contacts == 1
    assert audience.invalid_contacts == 1
    assert await CampaignContact.objects.filter(campaign=campaign).acount() == 1


async def test_audience_import_rejects_contacts_without_consent_evidence(
    db, campaign, campaign_actor
):
    audience = await import_campaign_audience(
        organisation_id=campaign.organisation_id,
        campaign_id=campaign.id,
        name="Unverified segment",
        consent_attested=True,
        actor=campaign_actor,
        contacts=[{"phone_number": "+2347010000001", "priority": 1}],
    )

    assert audience.total_contacts == 0
    assert audience.invalid_contacts == 1
    assert not await CampaignContact.objects.filter(campaign=campaign).aexists()


async def test_audience_import_requires_operator_attestation(
    db, campaign, campaign_actor
):
    with pytest.raises(ValidationError, match="attestation"):
        await import_campaign_audience(
            organisation_id=campaign.organisation_id,
            campaign_id=campaign.id,
            name="Unattested segment",
            actor=campaign_actor,
            contacts=[],
        )

    with pytest.raises(ValidationError, match="signed-in operator"):
        await import_campaign_audience(
            organisation_id=campaign.organisation_id,
            campaign_id=campaign.id,
            name="Unidentified attestation",
            consent_attested=True,
            contacts=[],
        )


async def test_preview_reports_eligible_contacts_and_forecast(
    db, campaign, campaign_actor
):
    mismatched = _consented_contact("+2347010000003", 2, "crm:consent-0003")
    mismatched["consent_purpose"] = OutboundCampaign.Purpose.COLLECTIONS
    audience = await import_campaign_audience(
        organisation_id=campaign.organisation_id,
        campaign_id=campaign.id,
        name="Review segment",
        consent_attested=True,
        actor=campaign_actor,
        contacts=[
            _consented_contact("+2347010000001", 1, "crm:consent-0001"),
            mismatched,
        ],
    )

    preview = await preview_campaign(campaign=campaign)

    assert audience.total_contacts == 1
    assert audience.invalid_contacts == 1
    assert audience.consent_attested is True
    assert str(audience.consent_attested_by_id) == campaign_actor.user_id
    assert audience.consent_attested_at is not None
    assert preview["can_approve"] is True
    assert preview["total_contacts"] == 1
    assert preview["eligible_contacts"] == 1
    assert preview["blocked_contacts"] == 0
    assert preview["invalid_contacts"] == 1
    assert preview["expected_charge_credits"] == 30
    assert preview["retry_ceiling_credits"] == 60
    assert preview["pricing_status"] == "provisional"
    assert "No credits are reserved or charged" in preview["pricing_note"]
    assert CampaignPreviewRead.model_validate(preview).can_approve
    assert AudienceRead.model_validate(audience).consent_attested


async def test_start_revalidates_consent_after_approval(db, campaign, campaign_actor):
    await import_campaign_audience(
        organisation_id=campaign.organisation_id,
        campaign_id=campaign.id,
        name="Review segment",
        consent_attested=True,
        actor=campaign_actor,
        contacts=[_consented_contact("+2347010000001", 1, "crm:consent-0001")],
    )

    approved = await approve_campaign(campaign=campaign)
    await CampaignContact.objects.filter(campaign=campaign).aupdate(
        consent_purpose=OutboundCampaign.Purpose.COLLECTIONS
    )

    with pytest.raises(ValidationError):
        await start_campaign(campaign=approved)

    await campaign.arefresh_from_db()
    assert campaign.status == OutboundCampaign.Status.APPROVED


async def test_board_audience_import_forwards_consent_evidence(
    db, campaign, campaign_actor
):
    consent_at = timezone.now() - timedelta(days=1)
    contact = SimpleNamespace(
        phone_number="+2347010000001",
        priority=1,
        consent_ref="crm:consent-0001",
        consent_at=consent_at,
        consent_purpose="service",
        time_zone="Africa/Lagos",
    )

    payload = SimpleNamespace(
        name="Board import",
        source_reference="crm:export-1",
        consent_attested=True,
        contacts=[contact],
    )

    expected = AsyncMock()
    with patch(
        "apps.campaigns.services.board.dialler.import_campaign_audience",
        new=expected,
    ):
        await ImportAudienceService(
            organisation_id=campaign.organisation_id,
            campaign_id=campaign.id,
            payload=payload,
            actor=campaign_actor,
        ).process()

    assert expected.await_args.kwargs["organisation_id"] == campaign.organisation_id
    assert expected.await_args.kwargs["campaign_id"] == campaign.id

    assert expected.await_args.kwargs["contacts"] == [
        {
            "phone_number": contact.phone_number,
            "priority": contact.priority,
            "consent_ref": contact.consent_ref,
            "consent_at": consent_at,
            "consent_purpose": contact.consent_purpose,
            "time_zone": contact.time_zone,
        }
    ]

    assert expected.await_args.kwargs["consent_attested"] is True


def test_contact_hours_use_contact_local_time_and_fail_closed(campaign):
    campaign.contact_hours_start = time(9, 0)
    campaign.contact_hours_end = time(17, 0)
    now = datetime(2026, 1, 15, 17, 0, tzinfo=UTC)
    new_york_contact = CampaignContact(time_zone="America/New_York")
    lagos_contact = CampaignContact(time_zone="Africa/Lagos")
    invalid_contact = CampaignContact(time_zone="Not/A_Zone")

    assert _in_contact_hours(campaign, now, contact=new_york_contact)
    assert not _in_contact_hours(campaign, now, contact=lagos_contact)
    assert not _in_contact_hours(campaign, now, contact=invalid_contact)


async def test_full_campaign_lifecycle_to_completion(
    db,
    organisation,
    contact_centre,
    channel_connection,
    voice_agent_version,
    campaign_actor,
):
    campaign = await _run_campaign(
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
        campaign_actor,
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
    db,
    organisation,
    contact_centre,
    channel_connection,
    voice_agent_version,
    campaign_actor,
):
    campaign = await _run_campaign(
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
        campaign_actor,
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


async def test_opt_out_finishes_pending_contacts(
    db, organisation, campaign, campaign_actor
):
    await import_campaign_audience(
        organisation_id=campaign.organisation_id,
        campaign_id=campaign.id,
        name="Segment A",
        consent_attested=True,
        actor=campaign_actor,
        contacts=[
            {
                "phone_number": "+2347010000033",
                "priority": 1,
                "consent_ref": "crm:consent-0033",
                "consent_at": timezone.now() - timedelta(days=1),
                "consent_purpose": OutboundCampaign.Purpose.SERVICE,
                "time_zone": "Africa/Lagos",
            }
        ],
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


async def test_persisted_contact_without_consent_evidence_is_never_dialled(
    db,
    organisation,
    contact_centre,
    channel_connection,
    voice_agent_version,
    campaign_actor,
):
    campaign = await _run_campaign(
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
        campaign_actor,
    )

    await CampaignContact.objects.filter(campaign=campaign).aupdate(consent_ref="")

    summary = await drive_dialling(batch_size=100)

    assert summary.campaign_dials == 0
    assert not await DialAttempt.objects.filter(campaign=campaign).aexists()
    contacts = [
        contact async for contact in CampaignContact.objects.filter(campaign=campaign)
    ]
    assert all(
        contact.status == CampaignContact.Status.FINISHED
        and contact.finished_reason == "consent_invalid"
        for contact in contacts
    )

    assert await OutboxEvent.objects.filter(
        aggregate_id__in=[contact.id for contact in contacts],
        event_type="campaign_contact.compliance_blocked",
    ).acount() == len(contacts)


async def test_suppression_blocks_dialling_and_can_be_lifted(
    db,
    organisation,
    contact_centre,
    channel_connection,
    voice_agent_version,
    campaign_actor,
):
    campaign = await _run_campaign(
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
        campaign_actor,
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
    db, organisation, contact_centre, channel_connection, interaction
):
    # A customer who spoke to us is called back at any hour.
    interaction.from_number = "+2347080000044"
    await interaction.asave(update_fields=["from_number"])

    callback = await create_callback_request(
        organisation=organisation,
        channel_connection=channel_connection,
        phone_number="+2347080000044",
        interaction=interaction,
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
    db,
    organisation,
    contact_centre,
    channel_connection,
    voice_agent_version,
    campaign_actor,
):
    campaign = await _run_campaign(
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
        campaign_actor,
    )

    assert (await drive_dialling(batch_size=100)).campaign_dials == 2
    attempt = await DialAttempt.objects.filter(campaign=campaign).afirst()
    assert attempt.status == S.DIALING

    # Backdate via QuerySet.update so auto_now does not overwrite.
    await DialAttempt.objects.filter(pk=attempt.pk).aupdate(
        updated_at=timezone.now() - timedelta(minutes=5)
    )

    with patch("apps.campaigns.services.dialling.facade._setting") as mock_setting:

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
    db,
    organisation,
    contact_centre,
    channel_connection,
    voice_agent_version,
    campaign_actor,
):
    campaign = await _run_campaign(
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
        campaign_actor,
    )

    contact = await _first_contact(campaign)
    # A worker reserved the dial, then died before recording the provider outcome.
    attempt = await DialAttempt.objects.acreate(
        organisation=organisation,
        organisation_id=campaign.organisation_id,
        campaign_id=campaign.id,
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
    db,
    organisation,
    contact_centre,
    channel_connection,
    voice_agent_version,
    campaign_actor,
):
    campaign = await _run_campaign(
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
        campaign_actor,
    )

    adapter = AsyncMock()
    adapter.place_call.return_value = OutboundCallResult(
        status="rejected", error_code="sip_trunk_missing"
    )

    with patch(
        "apps.campaigns.services.dialling.engine._adapter_for_connection",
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
    db,
    organisation,
    contact_centre,
    channel_connection,
    voice_agent_version,
    campaign_actor,
):
    campaign = await _run_campaign(
        organisation,
        contact_centre,
        channel_connection,
        voice_agent_version.voice_agent,
        campaign_actor,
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


# ---------------------------------------------------------------------------
# Eligibility rules: what preview reports and what the engine does per contact
# ---------------------------------------------------------------------------

_BROKEN_EVIDENCE = {
    "consent": {"consent_purpose": OutboundCampaign.Purpose.COLLECTIONS},
    "zone": {"time_zone": "Mars/Base"},
    "phone": {"phone_number": "0800"},
    "attempts": {"attempt_count": 2},
}


async def _contacts_with_one_problem_each(campaign, actor) -> dict:
    names = ["good", *_BROKEN_EVIDENCE, "suppressed", "opted_out"]
    await import_campaign_audience(
        organisation_id=campaign.organisation_id,
        campaign_id=campaign.id,
        name="Mixed",
        consent_attested=True,
        actor=actor,
        contacts=[
            _consented_contact(f"+234701000010{i}", i + 1, f"ref-{name}")
            for i, name in enumerate(names)
        ],
    )

    contacts = {
        name: await CampaignContact.objects.aget(consent_ref=f"ref-{name}")
        for name in names
    }
    for name, changes in _BROKEN_EVIDENCE.items():
        await CampaignContact.objects.filter(pk=contacts[name].pk).aupdate(**changes)
        await contacts[name].arefresh_from_db()

    await SuppressionEntry.objects.acreate(
        organisation_id=campaign.organisation_id,
        phone_number=contacts["suppressed"].phone_number,
    )

    await ContactPreference.objects.acreate(
        organisation_id=campaign.organisation_id,
        phone_number=contacts["opted_out"].phone_number,
        allow_calls=False,
    )

    return contacts


async def test_preview_checks_keep_their_order_wording_and_counts(
    db, campaign, campaign_actor
):
    await _contacts_with_one_problem_each(campaign, campaign_actor)

    preview = await preview_campaign(campaign=campaign)

    assert [
        (c["code"], c["passed"], c["blocking"], c["affected_contacts"], c["message"])
        for c in preview["checks"]
    ] == [
        ("audience", True, True, 0, "A non-empty, ready audience is staged."),
        (
            "purpose_agent_channel",
            True,
            True,
            0,
            "Purpose, pinned published agent version, and active outbound channel "
            "are eligible.",
        ),
        ("schedule", True, True, 0, "Schedule and contact-hour limits are valid."),
        (
            "consent",
            False,
            False,
            1,
            "1 contact(s) will be blocked for missing, future, or "
            "purpose-mismatched consent evidence.",
        ),
        (
            "time_zone",
            False,
            False,
            1,
            "1 contact(s) will be blocked for an invalid or missing IANA time zone.",
        ),
        (
            "phone",
            False,
            False,
            1,
            "1 contact(s) will be blocked for an invalid phone number.",
        ),
        (
            "suppression",
            False,
            False,
            2,
            "2 contact(s) will be blocked by opt-out or suppression rules.",
        ),
        (
            "attempts",
            False,
            False,
            1,
            "1 contact(s) are already exhausted, in flight, or not pending.",
        ),
        (
            "provisional_pricing",
            True,
            False,
            0,
            "Forecast only; this placeholder rate does not debit credits or create "
            "a charge.",
        ),
        ("eligible_contacts", True, True, 6, "1 contact(s) are eligible to dial."),
    ]

    assert preview["eligible_contacts"] == 1


async def test_engine_finishes_each_ineligible_contact_with_its_reason_and_event(
    db, campaign, campaign_actor
):
    contacts = await _contacts_with_one_problem_each(campaign, campaign_actor)

    await OutboundCampaign.objects.filter(pk=campaign.pk).aupdate(
        status=OutboundCampaign.Status.RUNNING,
        contact_hours_start=time(0, 0),
        contact_hours_end=time(23, 59, 59),
    )

    outcomes = {}
    for name, contact in contacts.items():
        if name == "good":
            continue

        plan = await _reserve_contact_dial(
            campaign_id=campaign.id, contact_id=contact.id, now=timezone.now()
        )
        assert plan is None
        await contact.arefresh_from_db()
        events = [
            (event.event_type, event.payload)
            async for event in OutboxEvent.objects.filter(aggregate_id=contact.id)
        ]
        stamped = contact.last_attempt_at is not None
        outcomes[name] = (contact.status, contact.finished_reason, stamped, events)

    finished = CampaignContact.Status.FINISHED
    assert outcomes == {
        "consent": (
            finished,
            "consent_invalid",
            False,
            [
                (
                    "campaign_contact.compliance_blocked",
                    {"reason": "invalid_consent_evidence"},
                )
            ],
        ),
        "zone": (finished, "invalid_time_zone", False, []),
        "phone": (finished, "invalid_phone_number", False, []),
        "attempts": (finished, "attempt_limit_reached", False, []),
        "suppressed": (
            finished,
            "suppressed",
            True,
            [
                (
                    "campaign_contact.suppressed",
                    {"phone_number": contacts["suppressed"].phone_number},
                )
            ],
        ),
        "opted_out": (
            finished,
            "suppressed",
            True,
            [
                (
                    "campaign_contact.suppressed",
                    {"phone_number": contacts["opted_out"].phone_number},
                )
            ],
        ),
    }


async def test_audience_import_that_collides_reports_it_and_saves_nothing(
    db, campaign, campaign_actor
):
    """A contact added behind the campaign lock trips the unique constraint."""

    bulk_create = CampaignContact.objects.bulk_create

    def collide(rows, **kwargs):
        twin = copy(rows[0])
        twin.id = uuid4()
        return bulk_create([*rows, twin], **kwargs)

    with patch.object(CampaignContact.objects, "bulk_create", side_effect=collide):
        with pytest.raises(ValidationError, match="Import them again"):
            await import_campaign_audience(
                organisation_id=campaign.organisation_id,
                campaign_id=campaign.id,
                name="Collides",
                consent_attested=True,
                actor=campaign_actor,
                contacts=[_consented_contact("+2347010000001", 1, "crm:consent-0001")],
            )

    assert not await campaign.audiences.aexists()
    assert not await campaign.contacts.aexists()
