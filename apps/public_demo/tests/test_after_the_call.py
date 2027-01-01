"""The server's time limit, deletion after 30 days, and what a call can't do."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.interactions.models import CallTranscript, Interaction, InteractionEvent
from apps.public_demo.models import DemoCall
from apps.public_demo.services.housekeeping import (
    CloseFinishedDemoCallsService,
    DeleteOldDemoTextsService,
)
from apps.public_demo.tests.conftest import Gone
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.facade import (
    end_worker_leg,
    initialize_voice_session,
    record_voice_session_event,
)
from apps.voice_agents.tools import execute_voice_tool

pytestmark = pytest.mark.integration

SAID = "My secret word is papaya."
REPORT = {"history": [{"type": "message", "role": "user", "content": [SAID]}]}


@pytest.fixture
def start_call(make_agent, api, media):
    """A visitor's call, as far as the voice worker asking for its settings."""

    async def start(*, minutes_ago: float = 0):
        if not await DemoCall.objects.aexists():
            await make_agent()

        assert (await api().start()).status_code == 201
        metadata = media.create_agent_dispatch.await_args.kwargs["metadata"]
        session = await initialize_voice_session(
            provider_connection_id=metadata["provider_connection_id"],
            provider_call_id=metadata["provider_call_id"],
            room_name=metadata["room_name"],
            voice_agent_version_id=metadata["voice_agent_version_id"],
            voice_agent_id=metadata["voice_agent_id"],
            simulation=True,
        )

        call = await DemoCall.objects.aget(call_name=metadata["room_name"])
        call.started_at = timezone.now() - timedelta(minutes=minutes_ago)
        await call.asave()

        return call, session

    return start


async def _close():
    return await CloseFinishedDemoCallsService().process()


# The server's own limit


async def test_a_call_past_the_limit_is_cut_off_even_with_people_on_it(
    start_call, media
):
    call, _ = await start_call(minutes_ago=3.5)
    media.list_participants.return_value = [{"identity": f"visitor-{call.id}"}]
    assert await _close() == 1
    media.delete_room.assert_awaited_once_with(call.call_name)
    await call.arefresh_from_db()
    assert call.end_reason == DemoCall.EndReason.TIME_LIMIT


async def test_a_call_in_progress_is_left_alone(start_call, media):
    call, _ = await start_call(minutes_ago=2)
    media.list_participants.return_value = [{"identity": f"visitor-{call.id}"}]
    assert await _close() == 0


async def test_a_visitor_still_joining_is_given_time(start_call):
    await start_call(minutes_ago=0.5)
    assert await _close() == 0


@pytest.mark.parametrize("room", ["only the agent", "gone"])
async def test_a_line_whose_visitor_left_is_freed(start_call, media, room):
    call, _ = await start_call(minutes_ago=1)

    if room == "gone":
        media.list_participants.side_effect = Gone()
        media.delete_room.side_effect = Gone()
    else:
        media.list_participants.return_value = [{"identity": "agent-1"}]

    assert await _close() == 1
    await call.arefresh_from_db()
    assert call.end_reason == DemoCall.EndReason.FINISHED


async def test_a_call_we_cannot_end_keeps_its_line(start_call, media):
    call, _ = await start_call(minutes_ago=10)
    media.delete_room.side_effect = ConnectionError("down")
    assert await _close() == 0
    await call.arefresh_from_db()
    assert call.ended_at is None


# What a call can't do


@pytest.mark.parametrize(
    "tool", ["request_human_handoff", "raise_ticket", "verify_caller_identity", "x"]
)
async def test_the_platform_refuses_every_other_tool(start_call, tool):
    _, session = await start_call()
    result = await execute_voice_tool(
        session=session, tool_name=tool, idempotency_key=f"k-{tool}", payload={}
    )
    assert result.status == "denied"


async def test_a_demo_call_belongs_to_the_demo_workspace_and_has_no_queue(
    start_call, workspace
):
    _, session = await start_call()
    interaction = await Interaction.objects.aget(pk=session.interaction_id)
    assert interaction.organisation_id == workspace[0].id
    assert interaction.is_simulation is True
    assert interaction.queue_id is None


async def test_no_summary_or_grading_runs_afterwards(start_call):
    from workers.ai_tasks import generate_interaction_summary
    from workers.outbox_tasks import _start_postcall

    _, session = await start_call()
    await end_worker_leg(session=session, reason="caller_hung_up")
    interaction = await Interaction.objects.aget(pk=session.interaction_id)
    assert interaction.status == Interaction.Status.COMPLETED
    skipped = await sync_to_async(generate_interaction_summary)(str(interaction.id))
    assert skipped == "skipped: not_applicable"

    with patch(
        "apps.interactions.services.postcall.starter.start_postcall_workflow"
    ) as postcall:
        await sync_to_async(_start_postcall)({"aggregate_id": str(interaction.id)})

    postcall.assert_not_called()


async def test_what_visitors_say_is_never_indexed_for_search(start_call):
    from apps.assistant.index.sweep import candidates

    _, session = await start_call()
    await end_worker_leg(session=session, reason="caller_hung_up")
    assert not await candidates(since=None).aexists()


# Deletion


@pytest.fixture
def storage():
    client = MagicMock()
    with patch(
        "apps.interactions.services.transcripts.artifacts._s3_client",
        return_value=client,
    ):
        yield client


async def _delete_old():
    return await DeleteOldDemoTextsService().process()


async def _finished_call(start_call, *, days_ago: int):
    call, session = await start_call()
    await record_voice_session_event(
        session=session,
        event_type="voice_session.report",
        source_event_id="report",
        payload=REPORT,
    )

    call.started_at = timezone.now() - timedelta(days=days_ago)
    call.ended_at = call.started_at
    await call.asave()

    return call, session


async def _words_kept(session) -> bool:
    events = [
        str(event.payload)
        async for event in InteractionEvent.objects.filter(
            interaction_id=session.interaction_id
        )
    ]

    trace = (await VoiceSession.objects.aget(pk=session.pk)).decision_trace
    return "papaya" in "".join(events) + str(trace)


async def test_after_30_days_what_was_said_is_gone(start_call, storage):
    call, session = await _finished_call(start_call, days_ago=31)
    assert await _words_kept(session)
    assert await _delete_old() == 1

    key = storage.delete_object.call_args.kwargs["Key"]
    assert key == f"transcripts/{session.interaction_id}.json"
    assert not await _words_kept(session)
    transcript = await CallTranscript.objects.aget(
        interaction_id=session.interaction_id
    )
    assert transcript.status == CallTranscript.Status.PURGED
    await call.arefresh_from_db()
    assert call.visitor_hash == ""
    assert await _delete_old() == 0


async def test_newer_calls_are_kept(start_call, storage):
    _, session = await _finished_call(start_call, days_ago=29)
    assert await _delete_old() == 0
    assert await _words_kept(session)


async def test_a_failed_deletion_is_tried_again(start_call, storage):
    _, session = await _finished_call(start_call, days_ago=31)
    storage.delete_object.side_effect = ConnectionError("storage down")
    assert await _delete_old() == 0
    assert await _words_kept(session)
    storage.delete_object.side_effect = None
    assert await _delete_old() == 1
