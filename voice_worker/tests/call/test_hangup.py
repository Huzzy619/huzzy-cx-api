"""Ending a call must disconnect the other side, not just the assistant."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.tools.functions import FunctionToolsBuilder
from voice_worker.call import hangup
from voice_worker.config.schemas import AgentConfig


def _job():
    job = MagicMock()
    job.delete_room = AsyncMock()
    return job


@pytest.mark.parametrize("channel", ["voice", "", None])
async def test_phone_and_browser_calls_delete_the_room(channel):
    job, client = _job(), AsyncMock()
    await hangup.hang_up(job, client, voice_session_id="vs-1", channel=channel)
    job.delete_room.assert_awaited_once()
    client.hang_up.assert_not_awaited()


async def test_whatsapp_calls_are_ended_by_the_platform():
    # Only the API holds the token that closes Meta's leg.
    job, client = _job(), AsyncMock()
    client.hang_up.return_value = {"hung_up": True}
    await hangup.hang_up(job, client, voice_session_id="vs-1", channel="whatsapp")
    client.hang_up.assert_awaited_once_with(voice_session_id="vs-1")
    job.delete_room.assert_not_awaited()


@pytest.mark.parametrize(
    "outcome", [TimeoutError("api down"), {"hung_up": False, "error": "whatsapp: x"}]
)
async def test_whatsapp_room_is_deleted_when_the_platform_cannot_hang_up(outcome):
    job, client = _job(), AsyncMock()
    client.hang_up.side_effect = [outcome, outcome]
    await hangup.hang_up(job, client, voice_session_id="vs-1", channel="whatsapp")
    assert client.hang_up.await_count == 2  # tried again before giving up
    job.delete_room.assert_awaited_once()


async def test_whatsapp_call_taken_over_by_a_person_is_left_alone():
    job, client = _job(), AsyncMock()
    client.hang_up.return_value = {"hung_up": False, "error": "handed_off"}
    await hangup.hang_up(job, client, voice_session_id="vs-1", channel="whatsapp")
    client.hang_up.assert_awaited_once()
    job.delete_room.assert_not_awaited()


async def test_max_duration_hangs_up_then_stops_the_job():
    order: list[str] = []
    job = _job()
    job.delete_room.side_effect = lambda: order.append("delete_room")
    job.shutdown.side_effect = lambda *a, **k: order.append("shutdown")

    await hangup.enforce_max_duration(
        job, AsyncMock(), voice_session_id="vs-1", channel="voice", seconds=0
    )

    assert order == ["delete_room", "shutdown"]


async def test_job_still_stops_when_hanging_up_fails():
    job = _job()
    job.delete_room.side_effect = ConnectionError("down")
    await hangup.enforce_max_duration(
        job, AsyncMock(), voice_session_id="vs-1", channel="voice", seconds=0
    )
    job.shutdown.assert_called_once()


def _end_tool(channel: str):
    context = VoiceAgentContext(
        organisation_id="org",
        voice_session_id="vs-1",
        interaction_id="ix",
        config=AgentConfig(tools=["end_interaction"]),
        client=AsyncMock(),
        channel=channel,
    )

    (toolset,) = FunctionToolsBuilder(context).build()
    return context, toolset


def test_end_interaction_deletes_the_room_for_phone_calls():
    _, toolset = _end_tool("voice")
    assert toolset._delete_room is True


async def test_end_interaction_on_whatsapp_hangs_up_after_the_goodbye(monkeypatch):
    context, toolset = _end_tool("whatsapp")
    context.client.hang_up.return_value = {"hung_up": True}
    job = _job()
    monkeypatch.setattr(
        "voice_worker.builders.tools.functions.get_job_context", lambda: job
    )
    assert toolset._delete_room is False

    await toolset._on_tool_completed(MagicMock())
    # Registered for shutdown, which happens after the goodbye has played.
    context.client.hang_up.assert_not_awaited()
    (callback,), _ = job.add_shutdown_callback.call_args
    await asyncio.wait_for(callback(), 1)
    context.client.hang_up.assert_awaited_once_with(voice_session_id="vs-1")
