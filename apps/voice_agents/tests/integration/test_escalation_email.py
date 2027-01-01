"""A handoff emails the agent's escalation contacts, once per call."""

from unittest.mock import AsyncMock, patch

import pytest
from django.core.cache import cache

from apps.voice_agents.services.handoff.escalation_email import (
    escalation_addresses,
    send_escalation_email_now,
)
from apps.voice_agents.tools import on_handoff
from testkit import factories

pytestmark = pytest.mark.integration

CONFIG = {
    "greeting": "Hi",
    "tools": ["request_human_handoff"],
    "escalation": {
        "enable_escalation": True,
        "email_addresses": ["lead@example.com", "ops@example.com"],
    },
}


@pytest.fixture
def session(db, organisation, contact_centre):
    cache.clear()
    agent = factories.VoiceAgentFactory(
        organisation=organisation, contact_centre=contact_centre, name="Ledgerly"
    )
    version = factories.VoiceAgentVersionFactory(
        voice_agent=agent, status="published", config=CONFIG
    )

    return factories.VoiceSessionFactory(
        organisation=organisation, voice_agent_version=version
    )


async def test_each_contact_hears_about_the_handoff_once(session):
    with patch(
        "apps.notifications.services.delivery.providers.send_email",
        AsyncMock(return_value=("console", "m1")),
    ) as send:
        await on_handoff(session=session, reason="wants a manager")
        await on_handoff(session=session, reason="transferred to a phone")

    assert sorted(c.kwargs["to"] for c in send.await_args_list) == [
        "lead@example.com",
        "ops@example.com",
    ]
    first = send.await_args_list[0].kwargs
    assert first["subject"] == "Handoff from Ledgerly"
    assert "wants a manager" in first["body"]


async def test_no_addresses_no_email(session):
    assert escalation_addresses({"escalation": {"enable_escalation": False}}) == []
    assert escalation_addresses({}) == []
    missing = "00000000-0000-0000-0000-000000000000"
    assert await send_escalation_email_now(voice_session_id=missing, reason="") == 0
