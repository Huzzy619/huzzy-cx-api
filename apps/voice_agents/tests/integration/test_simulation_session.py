"""Simulation start-session and draft-version initialize."""

from unittest.mock import AsyncMock, patch

import pytest

from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.facade import (
    create_voice_agent_version,
    initialize_voice_session,
    start_simulation_session,
)
from testkit import factories

pytestmark = pytest.mark.integration


@pytest.fixture
def draft_agent(db, organisation, contact_centre):
    factories.QueueFactory(
        organisation=organisation, contact_centre=contact_centre, name="General"
    )
    agent = factories.VoiceAgentFactory(
        organisation=organisation, contact_centre=contact_centre
    )
    version = create_voice_agent_version.sync(
        voice_agent=agent,
        config={
            "greeting": "Hi from draft.",
            "language": "en",
            "locale": "en-NG",
            "model": "gpt-6-sol",
            "tools": ["request_human_handoff", "end_interaction"],
        },
    )

    return agent, version


async def test_initialize_uses_draft_version_when_simulation(
    db, draft_agent, channel_connection
):
    agent, version = draft_agent
    session = await initialize_voice_session(
        provider_connection_id=channel_connection.provider_account_id,
        provider_call_id="sim-call-1",
        room_name="sim-room-1",
        voice_agent_version_id=str(version.id),
        voice_agent_id=str(agent.id),
        simulation=True,
    )

    assert session.voice_agent_version_id == version.id
    assert session.interaction.is_simulation is True
    assert session.interaction.queue_id is not None
    assert session.status == VoiceSession.Status.INITIALIZING


async def test_start_simulation_session_dispatches_and_returns_token(
    db, draft_agent, settings
):
    agent, version = draft_agent
    settings.LIVEKIT_URL = "ws://livekit:7880"
    settings.LIVEKIT_PUBLIC_URL = "ws://127.0.0.1:7880"
    settings.LIVEKIT_API_KEY = "devkey"
    settings.LIVEKIT_API_SECRET = "secret_dev_key_koracx_32chars_min"
    settings.VOICE_AGENT_NAME = "kora-voice-agent"

    control = AsyncMock()
    with patch(
        "apps.voice_agents.services.sessions.simulation.get_livekit_control",
        return_value=control,
    ):
        result = await start_simulation_session(
            voice_agent=agent,
            version_id=version.id,
            actor_identity="ada@test",
        )

    control.create_agent_dispatch.assert_awaited_once()
    kwargs = control.create_agent_dispatch.call_args.kwargs
    assert kwargs["agent_name"] == "kora-voice-agent"
    assert kwargs["metadata"]["simulation"] is True
    assert kwargs["metadata"]["voice_agent_version_id"] == str(version.id)
    assert result.token
    assert result.room_name.startswith("sim-")
    assert result.media_url == "ws://127.0.0.1:7880"
    assert result.voice_agent_version_id == version.id


async def test_a_simulation_can_call_as_a_customer(db, draft_agent, settings):
    agent, version = draft_agent
    settings.LIVEKIT_URL = "ws://livekit:7880"
    settings.LIVEKIT_API_KEY = "devkey"
    settings.LIVEKIT_API_SECRET = "secret_dev_key_koracx_32chars_min"
    control = AsyncMock()
    with patch(
        "apps.voice_agents.services.sessions.simulation.get_livekit_control",
        return_value=control,
    ):
        await start_simulation_session(
            voice_agent=agent, version_id=version.id, caller_number="0803 123 4567"
        )

    sent = control.create_agent_dispatch.await_args.kwargs["metadata"]
    assert sent["caller_number"] == "+2348031234567"


async def test_simulation_init_uses_the_given_caller_number(
    db, draft_agent, channel_connection
):
    agent, version = draft_agent
    session = await initialize_voice_session(
        provider_connection_id=channel_connection.provider_account_id,
        provider_call_id="sim-call-caller",
        room_name="sim-room-caller",
        voice_agent_version_id=str(version.id),
        voice_agent_id=str(agent.id),
        simulation=True,
        caller_number="+2348031234567",
    )

    assert session.interaction.from_number == "+2348031234567"

    anonymous = await initialize_voice_session(
        provider_connection_id=channel_connection.provider_account_id,
        provider_call_id="sim-call-anon",
        room_name="sim-room-anon",
        voice_agent_version_id=str(version.id),
        voice_agent_id=str(agent.id),
        simulation=True,
        caller_number="not a number",
    )

    assert anonymous.interaction.from_number == "simulation"


async def test_a_simulation_records_when_it_started(
    db, draft_agent, channel_connection
):
    # Real calls get started_at from the telephony "call started" event; a
    # simulation has no such event, so without this its duration is unknown.
    agent, version = draft_agent
    session = await initialize_voice_session(
        provider_connection_id=channel_connection.provider_account_id,
        provider_call_id="sim-call-started",
        room_name="sim-room-started",
        voice_agent_version_id=str(version.id),
        voice_agent_id=str(agent.id),
        simulation=True,
    )

    assert session.interaction.started_at is not None
    assert session.interaction.started_at == session.started_at
