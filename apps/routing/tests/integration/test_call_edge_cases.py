"""Calls that arrive late, fail part-way, or take a less common path."""

import asyncio
import uuid
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.agents.presence import PresenceStatus, set_presence
from apps.campaigns.models import DialAttempt
from apps.campaigns.services.dialling.engine import _record_dial_result
from apps.campaigns.services.dialling.outcome import report_dial_outcome
from apps.campaigns.tests.integration.test_outbound_livekit import (
    CALLEE,
    _attempt,
    _outbound_number,
)
from apps.common.exceptions import ValidationError
from apps.common.outbox import OutboxEvent
from apps.interactions.models import Interaction, InteractionSummary
from apps.interactions.services.postcall.enrichment import extract_core_wrapup
from apps.routing.services import request_human_handoff
from apps.routing.services.desk import accept_offer, wrap_up_interaction
from apps.telephony.ports import CanonicalVoiceEvent, OutboundCallResult
from apps.telephony.services.ingress.livekit import ingest_livekit_events, open_sip_call
from apps.telephony.services.whatsapp import _attach_cloud_hooks
from apps.telephony.tests.integration.test_livekit_ingress import (
    CALL_ID,
    CALLER,
    DID,
    ROOM,
    RecordingControl,
    _did,
)
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.facade import (
    end_worker_leg,
    issue_session_worker_credential,
)
from apps.voice_agents.services.sessions.hangup import hang_up_call
from apps.voice_agents.services.sessions.outbound import initialize_outbound_session
from apps.workflows.models import WorkflowDefinition
from apps.workflows.services.binding.ingress_bind import maybe_start_bound_run
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from workers.outbox_tasks import handle_domain_event

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

_DROP = "apps.routing.services.desk.drop_ai_from_live_room"


@pytest.fixture(autouse=True)
def _livekit(settings):
    settings.LIVEKIT_URL = ""
    settings.LIVEKIT_API_KEY = "devkey"
    settings.LIVEKIT_API_SECRET = "secret_dev_key_koracx_32chars_min"


@pytest.fixture(autouse=True)
def _no_object_storage():
    with patch(
        "apps.voice_agents.services.sessions.events._after_hangup",
        new_callable=AsyncMock,
    ):
        yield


async def _outbound_call(organisation, contact_centre, *, result="accepted"):
    """An outbound attempt with the agent's session open, before any report.

    ``result=None`` leaves the dialler's own result unrecorded.
    """

    connection = await _outbound_number(organisation, contact_centre)

    version = await factories.VoiceAgentVersionFactory.create(
        voice_agent=await factories.VoiceAgentFactory.create(
            organisation=organisation, contact_centre=contact_centre
        ),
        status="published",
        config={"greeting": "Hello", "tools": []},
    )

    attempt = await _attempt(organisation)
    room = f"out-{attempt.id}"

    async def record(status):
        await _record_dial_result(
            attempt_id=attempt.id,
            connection=connection,
            target_number=CALLEE,
            result=OutboundCallResult(
                status=status, provider_call_id=room if status == "accepted" else ""
            ),
            now=timezone.now(),
        )

    if result:
        await record(result)

    session = await initialize_outbound_session(
        attempt_id=attempt.id,
        channel_connection_id=connection.id,
        to_number=CALLEE,
        provider_call_id=room,
        room_name=room,
        voice_agent_version_id=str(version.id),
    )

    return attempt, session, record


async def _handoff(organisation, contact_centre, interaction_id):
    queue = await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    agent = await factories.AgentProfileFactory.create(organisation=organisation)
    await factories.AgentQueueMembershipFactory.create(
        organisation=organisation, agent=agent, queue=queue
    )

    await set_presence(
        organisation_id=organisation.id,
        agent_id=agent.id,
        status=PresenceStatus.AVAILABLE,
    )

    interaction = await Interaction.objects.select_related("organisation").aget(
        pk=interaction_id
    )
    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)

    with patch(_DROP, new_callable=AsyncMock, return_value=["agent-job"]):
        await accept_offer(assignment_id=outcome.assignment_id, agent=agent)


def _caller_left(session):
    return CanonicalVoiceEvent(
        provider_connection_id="",
        event_type="call.ended",
        provider_event_id=f"left-{session.id}",
        provider_call_id="",
        room_name=session.room_name,
        from_number="",
        to_number="",
        occurred_at=None,
        raw_event={},
    )


# 1. A person takes over an answered outbound call.


@pytest.mark.parametrize("callee_hangs_up_first", [False, True])
async def test_outbound_call_can_be_handed_off_and_wrapped_up(
    organisation, contact_centre, callee_hangs_up_first
):
    attempt, session, _ = await _outbound_call(organisation, contact_centre)
    await report_dial_outcome(session=session, attempt_id=attempt.id, status="answered")
    await session.arefresh_from_db()

    await _handoff(organisation, contact_centre, session.interaction_id)
    interaction = await Interaction.objects.aget(pk=session.interaction_id)
    assert interaction.status == Interaction.Status.IN_PROGRESS

    if callee_hangs_up_first:
        await ingest_livekit_events(events=[_caller_left(session)])
        await interaction.arefresh_from_db()
        assert interaction.status == Interaction.Status.WRAP_UP

    with patch(
        "apps.routing.services.desk.hang_up_call",
        new_callable=AsyncMock,
        return_value={"hung_up": True},
    ):
        done = await wrap_up_interaction(
            organisation_id=organisation.id,
            interaction_id=interaction.id,
            code="resolved",
        )

    assert done.status == Interaction.Status.COMPLETED

    # A finished call must stop holding a dialling slot. Deliver the events as
    # the outbox does, oldest first.
    with patch("workers.outbox_tasks.ack_outbox_delivered.delay"):
        async for event in OutboxEvent.objects.filter(
            aggregate_id=interaction.id
        ).order_by("created_at"):
            await sync_to_async(handle_domain_event)(event.envelope())

    await attempt.arefresh_from_db()
    assert attempt.status == DialAttempt.Status.COMPLETED


# 2. The dial report arrives before, or instead of, the dialler's own result.


async def test_report_that_beats_the_dialler_is_kept(organisation, contact_centre):
    attempt, session, record = await _outbound_call(
        organisation, contact_centre, result=None
    )

    await report_dial_outcome(session=session, attempt_id=attempt.id, status="busy")
    await record("accepted")  # the dialler catches up and must not reopen it

    await attempt.arefresh_from_db()
    assert attempt.status == DialAttempt.Status.ABANDONED
    assert attempt.interaction_id == session.interaction_id
    assert attempt.provider_call_id == f"out-{attempt.id}"
    interaction = await Interaction.objects.aget(pk=session.interaction_id)
    assert interaction.status == Interaction.Status.FAILED


@pytest.mark.parametrize(
    ("status", "expected"),
    [("answered", "connected"), ("no_answer", "abandoned")],
)
async def test_report_resolves_a_dispatch_of_unknown_outcome(
    organisation, contact_centre, status, expected
):
    # The dispatch request timed out, but LiveKit had accepted it.
    attempt, session, _ = await _outbound_call(
        organisation, contact_centre, result="unknown"
    )
    await attempt.arefresh_from_db()
    assert attempt.status == DialAttempt.Status.UNKNOWN

    await report_dial_outcome(session=session, attempt_id=attempt.id, status=status)

    await attempt.arefresh_from_db()
    assert attempt.status == expected
    assert attempt.interaction_id == session.interaction_id


# 3 and 8. Inbound hooks that fail, and numbers bound to a workflow.


async def test_workflow_binding_can_be_resolved_from_async_code(organisation):
    run = await maybe_start_bound_run(
        organisation_id=organisation.id,
        workflow_definition_id=uuid.uuid4(),
        has_simple_agent=True,
        interaction_id=uuid.uuid4(),
        trigger_event="inbound.voice",
    )
    assert run is None


# 11. The caller hangs up while the worker is still starting.


async def _ended_session(organisation, interaction, *, ago: timedelta):
    version = await factories.VoiceAgentVersionFactory.create(
        voice_agent=await factories.VoiceAgentFactory.create(
            organisation=organisation, contact_centre=interaction.contact_centre
        ),
        status="published",
        config={"greeting": "Hello", "tools": []},
    )
    return await factories.VoiceSessionFactory.create(
        organisation=organisation,
        interaction=interaction,
        voice_agent_version=version,
        room_name=f"call-{uuid.uuid4()}",
        status=VoiceSession.Status.ENDED,
        ended_at=timezone.now() - ago,
    )


async def test_worker_can_still_report_a_call_that_just_ended(
    organisation, interaction
):
    session = await _ended_session(organisation, interaction, ago=timedelta(seconds=2))

    credential = await issue_session_worker_credential(
        session_id=session.id, principal=None
    )
    assert credential["session_id"] == session.id

    await end_worker_leg(session=session, reason="completed")
    await interaction.arefresh_from_db()
    assert interaction.status == Interaction.Status.COMPLETED


async def test_long_ended_call_gets_no_credential(organisation, interaction):
    session = await _ended_session(organisation, interaction, ago=timedelta(hours=1))
    with pytest.raises(ValidationError, match="not live"):
        await issue_session_worker_credential(session_id=session.id, principal=None)


# 9. WhatsApp setup finishing after the recording has started.


async def test_whatsapp_hooks_keep_the_recording_id(organisation, interaction):
    session = await factories.VoiceSessionFactory.create(
        organisation=organisation, interaction=interaction, room_name="wa-1"
    )
    stale = await VoiceSession.objects.aget(pk=session.pk)
    await VoiceSession.objects.filter(pk=session.pk).aupdate(egress_id="EG_live")

    async def _slow_metadata(**kwargs):
        await asyncio.sleep(0)

    control = AsyncMock()
    control.set_room_metadata.side_effect = _slow_metadata
    await _attach_cloud_hooks(
        control=control, session=stale, interaction=interaction, room_name="wa-1"
    )

    await session.arefresh_from_db()
    assert session.egress_id == "EG_live"


@pytest.mark.parametrize("failure", [RuntimeError("temporal down"), "cancelled"])
async def test_failed_workflow_start_does_not_cost_the_caller_their_agent(
    organisation, contact_centre, monkeypatch, failure
):
    did = await _did(organisation, contact_centre)
    did.workflow_definition = await WorkflowDefinition.objects.acreate(
        organisation=organisation, name="Inbound", draft_json={}
    )
    await did.asave(update_fields=["workflow_definition"])
    monkeypatch.setattr(
        "apps.telephony.services.ingress.livekit.get_livekit_control",
        lambda: RecordingControl(),
    )
    error = asyncio.CancelledError() if failure == "cancelled" else failure
    start = AsyncMock(side_effect=[error, None])
    monkeypatch.setattr(
        "apps.workflows.services.binding.ingress_bind.maybe_start_bound_run", start
    )

    event = CanonicalVoiceEvent(
        provider_connection_id="ST_1",
        provider_call_id=CALL_ID,
        provider_event_id="evt-1",
        event_type="call.initiated",
        from_number=CALLER,
        to_number=DID,
        room_name=ROOM,
    )

    if failure == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await open_sip_call(event)
    else:
        await open_sip_call(event)  # the call carries on
        session = await VoiceSession.objects.aget(room_name=ROOM)
        assert "workflow" in session.hook_error

    # The other reporter, or a redelivery, gets to try again, and only once more.
    await open_sip_call(event)
    await open_sip_call(event)
    assert start.await_count == 2


# 4. The post-call draft is made before the agent has chosen a disposition.


async def test_postcall_draft_follows_the_agents_disposition(settings, interaction):
    settings.TEMPORAL_POSTCALL = "temporal"
    ids = {
        "interaction_id": interaction.id,
        "organisation_id": interaction.organisation_id,
    }
    first = await extract_core_wrapup(**ids)
    assert first["disposition_draft"] == ""

    interaction.disposition_code = "refund"
    await interaction.asave(update_fields=["disposition_code"])
    second = await extract_core_wrapup(**ids)

    assert second["disposition_draft"] == "refund"
    summary = await InteractionSummary.objects.aget(interaction=interaction)
    assert summary.temporal_disposition == "refund"


# 6 and 7. Hang-ups asked for through the platform.


async def test_failed_hang_up_is_recorded_on_the_session(organisation, interaction):
    session = await factories.VoiceSessionFactory.create(
        organisation=organisation, interaction=interaction, room_name="r-1"
    )
    control = AsyncMock()
    control.delete_room.side_effect = ConnectionError("down")
    with patch(
        "apps.telephony.services.livekit.media_plane.MediaPlane.control",
        return_value=control,
    ):
        result = await hang_up_call(session)

    assert result["hung_up"] is False
    await session.arefresh_from_db()
    assert "hang-up failed" in session.hook_error


async def test_assistant_cannot_hang_up_a_call_a_person_has_taken_over(
    organisation, interaction
):
    session = await _ended_session(organisation, interaction, ago=timedelta(0))
    await VoiceSession.objects.filter(pk=session.pk).aupdate(
        status=VoiceSession.Status.ACTIVE,
        ended_at=None,
        ai_leg_ended_at=timezone.now(),
    )

    token = (
        await issue_session_worker_credential(session_id=session.id, principal=None)
    )["token"]

    with patch(
        "apps.voice_agents.services.sessions.hangup.hang_up_call",
        new=AsyncMock(return_value={"hung_up": True}),
    ) as hang_up:
        response = await AuthenticatedTestAsyncClient().post(
            f"/api/v1/{organisation.id}/internal/voice/sessions/{session.id}/hangup",
            data="{}",
            content_type="application/json",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200, response.content
    assert response.json() == {"hung_up": False, "error": "handed_off"}
    hang_up.assert_not_awaited()
