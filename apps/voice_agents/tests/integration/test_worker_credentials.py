"""Session-bound voice worker credentials."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from django.test import override_settings

from apps.voice_agents.models import VoiceSession
from apps.voice_agents.tokens import issue_voice_worker_token
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import decode_token

pytestmark = pytest.mark.integration

SECRET = "worker-creds-test-secret"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    AUTH_TOKEN_ALGORITHM="HS256",
    VOICE_WORKER_TOKEN="bootstrap-secret",
)


def _client(token: str) -> AuthenticatedTestAsyncClient:
    return AuthenticatedTestAsyncClient(token=token)


async def _mint(voice_session) -> str:
    response = await _client("bootstrap-secret").post(
        "/api/v1/internal/voice/credentials",
        json={"voice_session_id": str(voice_session.id)},
    )
    return response.json()["token"]


async def test_mint_returns_session_bound_token(db, voice_session, voice_agent_version):
    with override_settings(**AUTH_SETTINGS):
        response = await _client("bootstrap-secret").post(
            "/api/v1/internal/voice/credentials",
            json={
                "voice_session_id": str(voice_session.id),
                "room_name": voice_session.room_name,
            },
        )
        assert response.status_code == 200
        body = response.json()
        claims = decode_token(body["token"])
        assert claims.raw["token_kind"] == "voice_worker"
        assert claims.raw["scope"] == "voice.worker"
        assert claims.raw["session_id"] == str(voice_session.id)
        assert claims.raw["agent_id"] == str(voice_agent_version.voice_agent_id)
        assert claims.organisation_id == str(voice_session.organisation_id)
        expires = datetime.fromtimestamp(claims.raw["exp"], tz=UTC)
        assert expires - datetime.now(UTC) < timedelta(minutes=30)


async def test_minted_credential_authenticates_internal_api(
    db, voice_session, voice_agent_version
):
    with override_settings(**AUTH_SETTINGS):
        minted = await _mint(voice_session)

        response = await _client(minted).post(
            f"/api/v1/{voice_session.organisation_id}/internal/voice/sessions/{voice_session.id}/events",
            json={
                "event_type": "call.started",
                "source_event_id": "evt-cred-1",
                "occurred_at": datetime.now(UTC).isoformat(),
                "payload": {},
            },
        )
    assert response.status_code in (200, 202)


async def test_credential_rejected_for_other_session(
    db, voice_session, voice_agent_version, organisation, interaction
):
    from testkit import factories

    other = await factories.VoiceSessionFactory.create(
        organisation=organisation,
        interaction=interaction,
        voice_agent_version=voice_agent_version,
        room_name="room-other-session",
    )
    with override_settings(**AUTH_SETTINGS):
        minted = await _mint(voice_session)

        response = await _client(minted).post(
            f"/api/v1/{organisation.id}/internal/voice/sessions/{other.id}/end",
            json={"reason": "test"},
        )
    assert response.status_code == 403


async def test_forged_credential_rejected(db, voice_session):
    with override_settings(**AUTH_SETTINGS):
        response = await _client("not.a.token").post(
            f"/api/v1/{voice_session.organisation_id}/internal/voice/sessions/{voice_session.id}/events",
            json={
                "event_type": "call.started",
                "source_event_id": "evt-forged",
                "occurred_at": datetime.now(UTC).isoformat(),
                "payload": {},
            },
        )
    assert response.status_code in (401, 403)


async def test_worker_token_cannot_auth_public_api(db, organisation):
    with override_settings(**AUTH_SETTINGS):
        token, _ = issue_voice_worker_token(
            organisation_id=organisation.id,
            voice_agent_id=organisation.id,
            session_id=organisation.id,
        )
        response = await _client(token).get(
            f"/api/v1/{organisation.id}/agents/presence",
            headers={"X-Organisation-Id": str(organisation.id)},
        )
    assert response.status_code in (401, 403)


async def test_ended_session_cannot_mint(db, voice_session):
    voice_session.status = VoiceSession.Status.ENDED
    await voice_session.asave(update_fields=["status"])
    with override_settings(**AUTH_SETTINGS):
        response = await _client("bootstrap-secret").post(
            "/api/v1/internal/voice/credentials",
            json={"voice_session_id": str(voice_session.id)},
        )
    assert response.status_code == 400
    assert "not live" in response.json()["detail"]
