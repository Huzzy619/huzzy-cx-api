"""The shared worker token only starts sessions; everything else is bound."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from apps.voice_agents.checks import require_strong_worker_token
from apps.voice_agents.tokens import issue_voice_worker_token
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import decode_token

pytestmark = pytest.mark.integration

SHARED = "bootstrap-secret"
SETTINGS = dict(
    VOICE_WORKER_TOKEN=SHARED,
    TEMPORAL_WORKER_TOKEN="temporal-secret",
    VOICE_WORKER_TOKEN_TTL_SECONDS=900,
)


@pytest.fixture(autouse=True)
def _settings():
    with override_settings(**SETTINGS):
        yield


def _client(token):
    return AuthenticatedTestAsyncClient(token=token)


def _session_routes(session):
    base = f"/api/v1/{session.organisation_id}/internal"
    voice = f"{base}/voice/sessions/{session.id}"
    sid = str(session.id)
    return [
        (f"{voice}/events", {"event_type": "x", "source_event_id": "1"}),
        (f"{voice}/end", {"reason": "x"}),
        (f"{voice}/start-egress", {}),
        (f"{voice}/hangup", {}),
        (f"{voice}/dial-outcome", {"attempt_id": str(uuid4()), "status": "busy"}),
        (f"{base}/voice/triage", {"voice_session_id": sid, "transcript": "hi"}),
        (
            f"{base}/voice/tools/run",
            {"voice_session_id": sid, "tool_name": "x", "idempotency_key": "k"},
        ),
        (f"{base}/routing/escalate", {"voice_session_id": sid, "reason": "x"}),
    ]


async def test_shared_token_cannot_act_on_a_session(db, voice_session):
    for path, body in _session_routes(voice_session):
        response = await _client(SHARED).post(path, json=body)
        assert response.status_code in (401, 403), path


async def test_shared_token_cannot_run_integration_tools(db, organisation, interaction):
    response = await _client(SHARED).post(
        f"/api/v1/{organisation.id}/internal/tools/execute",
        json={
            "interaction_id": str(interaction.id),
            "tool_name": "getTransaction",
            "parameters": {},
            "idempotency_key": "k",
        },
    )
    assert response.status_code in (401, 403)


async def test_session_token_cannot_run_tools_on_another_interaction(
    db, organisation, voice_session, voice_agent_version
):
    other = await factories.InteractionFactory.create(organisation=organisation)
    token, _ = issue_voice_worker_token(
        organisation_id=organisation.id,
        voice_agent_id=voice_agent_version.voice_agent_id,
        session_id=voice_session.id,
    )
    response = await _client(token).post(
        f"/api/v1/{organisation.id}/internal/tools/execute",
        json={
            "interaction_id": str(other.id),
            "tool_name": "getTransaction",
            "parameters": {},
            "idempotency_key": "k",
        },
    )
    assert response.status_code == 403


async def test_session_token_cannot_start_other_sessions(
    db, voice_session, voice_agent_version
):
    token, _ = issue_voice_worker_token(
        organisation_id=voice_session.organisation_id,
        voice_agent_id=voice_agent_version.voice_agent_id,
        session_id=voice_session.id,
    )
    response = await _client(token).post(
        "/api/v1/internal/voice/sessions/initialize",
        json={
            "provider_connection_id": "anything",
            "provider_call_id": "c",
            "room_name": "r",
        },
    )
    assert response.status_code == 403


@pytest.mark.parametrize(("max_call", "expected"), [(None, 900), (3600, 3900)])
async def test_session_token_outlives_the_longest_call(
    db, voice_session, voice_agent_version, max_call, expected
):
    voice_agent_version.config = {"greeting": "Hi", "max_call_seconds": max_call}
    await voice_agent_version.asave(update_fields=["config"])
    response = await _client(SHARED).post(
        "/api/v1/internal/voice/credentials",
        json={"voice_session_id": str(voice_session.id)},
    )
    assert response.status_code == 200, response.content
    claims = decode_token(response.json()["token"])
    lifetime = datetime.fromtimestamp(claims.raw["exp"], tz=UTC) - datetime.now(UTC)
    assert abs(lifetime - timedelta(seconds=expected)) < timedelta(seconds=30)


@pytest.mark.parametrize("token", ["", "dev-voice-worker-token", "short-secret"])
def test_production_refuses_a_weak_shared_token(token):
    with pytest.raises(ImproperlyConfigured, match="VOICE_WORKER_TOKEN"):
        require_strong_worker_token(token)


def test_production_accepts_a_long_random_token():
    require_strong_worker_token("k" * 48)
