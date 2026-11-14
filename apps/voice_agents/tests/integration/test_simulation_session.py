"""Simulation start-session and draft-version initialize."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions import (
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
            "language": "en-NG",
            "model": "gpt-4o-mini",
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
        "apps.voice_agents.services.sessions.get_livekit_control",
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
    assert result.livekit_url == "ws://127.0.0.1:7880"
    assert result.voice_agent_version_id == version.id
