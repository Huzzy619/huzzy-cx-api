"""The assistant leaving a call is not the call ending."""

from unittest.mock import AsyncMock, patch

import pytest
from django.test import override_settings
from livekit.protocol.models import ParticipantInfo

from apps.agents.presence import PresenceStatus, set_presence
from apps.common.outbox import OutboxEvent
from apps.interactions.models import Interaction
from apps.routing.bridge import ai_participant_identities
from apps.routing.services import request_human_handoff
from apps.routing.services.desk import accept_offer, wrap_up_interaction
from apps.telephony.ports import CanonicalVoiceEvent
from apps.telephony.services.ingress.livekit import ingest_livekit_events
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.facade import end_voice_session, end_worker_leg
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

LIVEKIT = dict(
    LIVEKIT_URL="",
    LIVEKIT_API_KEY="devkey",
    LIVEKIT_API_SECRET="secret_dev_key_koracx_32chars_min",
)
_DROP = "apps.routing.services.desk.drop_ai_from_live_room"


@pytest.fixture(autouse=True)
def _livekit_settings():
    with override_settings(**LIVEKIT):
        yield


@pytest.fixture(autouse=True)
def _no_object_storage():
    with patch(
        "apps.voice_agents.services.sessions.events._after_hangup",
        new_callable=AsyncMock,
    ) as follow_ups:
        yield follow_ups


@pytest.fixture
def queue(db, organisation, contact_centre):
    return factories.QueueFactory(
        organisation=organisation, contact_centre=contact_centre
    )


async def _live_call(organisation, interaction) -> VoiceSession:
    return await factories.VoiceSessionFactory.create(
        organisation=organisation,
        interaction=interaction,
        room_name=f"call-{interaction.id}",
        status=VoiceSession.Status.ACTIVE,
    )


async def _offer(organisation, queue, interaction):
    agent = await factories.AgentProfileFactory.create(organisation=organisation)
    await factories.AgentQueueMembershipFactory.create(
        organisation=organisation, agent=agent, queue=queue
    )

    await set_presence(
        organisation_id=organisation.id,
        agent_id=agent.id,
        status=PresenceStatus.AVAILABLE,
    )

    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)

    return agent, outcome.assignment_id


async def _handed_off_call(organisation, queue, interaction) -> VoiceSession:
    session = await _live_call(organisation, interaction)
    agent, assignment_id = await _offer(organisation, queue, interaction)

    with patch(_DROP, new_callable=AsyncMock, return_value=["agent-job"]):
        await accept_offer(assignment_id=assignment_id, agent=agent)

    await session.arefresh_from_db()
    return session


async def _status(interaction) -> str:
    await interaction.arefresh_from_db()
    return interaction.status


async def _count(event_type: str, interaction) -> int:
    return await OutboxEvent.objects.filter(
        event_type=event_type, aggregate_id=interaction.id
    ).acount()


def _caller_hung_up(session, event_id="evt-left") -> CanonicalVoiceEvent:
    return CanonicalVoiceEvent(
        provider_connection_id="",
        event_type="call.ended",
        provider_event_id=f"{event_id}-{session.id}",
        provider_call_id="",
        room_name=session.room_name,
        from_number="",
        to_number="",
        occurred_at=None,
        raw_event={},
    )


async def test_accepting_handoff_keeps_interaction_in_progress(
    organisation, queue, interaction
):
    session = await _handed_off_call(organisation, queue, interaction)

    # What the worker does when LiveKit removes it from the room.
    await end_worker_leg(session=session, reason="completed")

    await session.arefresh_from_db()
    assert await _status(interaction) == Interaction.Status.IN_PROGRESS
    assert session.status == VoiceSession.Status.ACTIVE
    assert session.ai_leg_ended_at is not None
    assert await _count("interaction.completed", interaction) == 0


async def test_handoff_is_recorded_before_the_assistant_is_removed(
    organisation, queue, interaction
):
    session = await _live_call(organisation, interaction)
    agent, assignment_id = await _offer(organisation, queue, interaction)
    seen: list = []

    async def _drop(plane, room_name):
        row = await VoiceSession.objects.aget(pk=session.pk)
        seen.append(row.ai_leg_ended_at)
        # The worker reacts at once, before accept has returned.
        await end_worker_leg(session=row, reason="completed")

        return ["agent-job"]

    with patch(_DROP, side_effect=_drop):
        await accept_offer(assignment_id=assignment_id, agent=agent)

    assert seen and seen[0] is not None
    assert await _status(interaction) == Interaction.Status.IN_PROGRESS


async def test_caller_hangup_after_handoff_goes_to_after_call_then_completes_once(
    organisation, queue, interaction, _no_object_storage
):
    session = await _handed_off_call(organisation, queue, interaction)

    await ingest_livekit_events(events=[_caller_hung_up(session)])
    await ingest_livekit_events(events=[_caller_hung_up(session, "evt-room")])

    await session.arefresh_from_db()
    assert session.status == VoiceSession.Status.ENDED
    assert await _status(interaction) == Interaction.Status.WRAP_UP
    assert await _count("interaction.wrap_up", interaction) == 1
    assert _no_object_storage.await_count == 1

    await wrap_up_interaction(
        organisation_id=organisation.id,
        interaction_id=interaction.id,
        code="resolved",
    )

    await end_voice_session(session=session, reason="late")

    assert await _status(interaction) == Interaction.Status.COMPLETED
    assert interaction.disposition_code == "resolved"
    assert await _count("interaction.completed", interaction) == 1


async def test_wrap_up_while_connected_ends_the_voice_session(
    organisation, queue, interaction, _no_object_storage
):
    session = await _handed_off_call(organisation, queue, interaction)

    await wrap_up_interaction(
        organisation_id=organisation.id,
        interaction_id=interaction.id,
        code="resolved",
    )

    await session.arefresh_from_db()
    assert session.status == VoiceSession.Status.ENDED
    assert await _status(interaction) == Interaction.Status.COMPLETED
    assert _no_object_storage.await_count == 1


async def test_worker_report_after_the_hangup_webhook_still_completes(
    organisation, interaction
):
    session = await _live_call(organisation, interaction)

    await ingest_livekit_events(events=[_caller_hung_up(session)])
    # Not completed yet: the worker has not stored its transcript.
    assert await _status(interaction) != Interaction.Status.COMPLETED
    await session.arefresh_from_db()
    await end_worker_leg(session=session, reason="completed")

    assert await _status(interaction) == Interaction.Status.COMPLETED
    assert await _count("interaction.completed", interaction) == 1


async def test_repeated_worker_end_completes_once(organisation, interaction):
    session = await _live_call(organisation, interaction)

    await end_worker_leg(session=session, reason="completed")
    await end_worker_leg(session=session, reason="completed")

    assert await _status(interaction) == Interaction.Status.COMPLETED
    assert await _count("interaction.completed", interaction) == 1


async def test_failed_job_does_not_complete_the_interaction(organisation, interaction):
    session = await _live_call(organisation, interaction)

    await end_worker_leg(session=session, reason="failed")

    assert await _status(interaction) != Interaction.Status.COMPLETED


async def test_what_people_say_after_a_handoff_is_transcribed(
    organisation, queue, interaction
):
    with patch(
        "apps.telephony.services.direct_calls.person_call.send_scribe",
        new_callable=AsyncMock,
        return_value=True,
    ) as send_scribe:
        session = await _handed_off_call(organisation, queue, interaction)

    send_scribe.assert_awaited_once()
    assert send_scribe.await_args.kwargs["session"].pk == session.pk
    # The phone call is already up; nothing is dialled.
    assert "dial" not in send_scribe.await_args.kwargs


def test_removing_the_assistant_leaves_the_scribe():
    participants = [
        {"identity": "agent-AJ_1", "kind": ParticipantInfo.Kind.AGENT},
        {"identity": "scribe-AJ_2", "kind": ParticipantInfo.Kind.AGENT},
        {"identity": "sip-caller", "kind": ParticipantInfo.Kind.SIP},
    ]

    assert ai_participant_identities(participants) == ["agent-AJ_1"]
