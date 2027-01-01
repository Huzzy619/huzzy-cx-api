"""Security tests for the internal voice worker API."""

import pytest
from django.test import override_settings

from apps.voice_agents.services.sessions.facade import publish_voice_agent_version
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = pytest.mark.security

WORKER_TOKEN = "test-worker-token"

INIT_PAYLOAD = {
    "provider_connection_id": "x",
    "provider_call_id": "y",
    "room_name": "z",
}


INITIALIZE_PATH = "/api/v1/internal/voice/sessions/initialize"


@pytest.fixture
def published_agent(db, organisation, contact_centre):
    agent = factories.VoiceAgentFactory(
        organisation=organisation, contact_centre=contact_centre
    )
    version = factories.VoiceAgentVersionFactory(voice_agent=agent, version=1)
    publish_voice_agent_version.sync(version=version)
    agent.refresh_from_db()

    return agent


@override_settings(VOICE_WORKER_TOKEN=WORKER_TOKEN)
async def test_worker_endpoint_requires_token(db):
    response = await AuthenticatedTestAsyncClient().post(
        INITIALIZE_PATH, json=INIT_PAYLOAD
    )
    assert response.status_code == 401


@override_settings(VOICE_WORKER_TOKEN=WORKER_TOKEN)
async def test_worker_endpoint_rejects_wrong_token(db):
    response = await AuthenticatedTestAsyncClient(token="wrong").post(
        INITIALIZE_PATH, json=INIT_PAYLOAD
    )
    assert response.status_code == 401


@override_settings(VOICE_WORKER_TOKEN=WORKER_TOKEN)
async def test_worker_can_initialize_session(db, published_agent, channel_connection):
    response = await AuthenticatedTestAsyncClient(token=WORKER_TOKEN).post(
        INITIALIZE_PATH,
        json={
            "provider_connection_id": channel_connection.provider_account_id,
            "provider_call_id": "provider-call-auth",
            "room_name": "room-auth",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["organisation_id"] == str(published_agent.organisation_id)
    assert body["voice_agent_version_id"] == str(published_agent.active_version_id)
    assert "# Current date and time" in body["config"]["system_prompt"]


@override_settings(VOICE_WORKER_TOKEN=WORKER_TOKEN)
async def test_user_access_token_cannot_call_worker_api(
    db, published_agent, channel_connection
):
    user = await factories.UserFactory.create()
    response = await AuthenticatedTestAsyncClient().post(
        INITIALIZE_PATH,
        user_id=user.id,
        organisation_id=published_agent.organisation_id,
        json={
            "provider_connection_id": channel_connection.provider_account_id,
            "provider_call_id": "provider-call-user",
            "room_name": "room-user",
        },
    )

    assert response.status_code == 401
