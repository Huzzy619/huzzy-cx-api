"""Session-bound voice worker credentials."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from django.test import Client, override_settings

from testkit.tokens import decode_token
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.tokens import issue_voice_worker_token

pytestmark = pytest.mark.integration

SECRET = "worker-creds-test-secret"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    AUTH_TOKEN_ALGORITHM="HS256",
    VOICE_WORKER_TOKEN="bootstrap-secret",
)


def _auth(token: str) -> dict[str, str]:
    return {
        "HTTP_AUTHORIZATION": f"Bearer {token}",
        "content_type": "application/json",
    }


def test_mint_returns_session_bound_token(
    db, voice_session, voice_agent_version
):
    with override_settings(**AUTH_SETTINGS):
        response = Client().post(
            "/api/v1/internal/voice/credentials",
            data={
                "voice_session_id": str(voice_session.id),
                "room_name": voice_session.room_name,
            },
            **_auth("bootstrap-secret"),
        )
        assert response.status_code == 200
        body = response.json()
        claims = decode_token(body["token"])
        assert claims.raw["token_kind"] == "voice_worker"
        assert claims.raw["scope"] == "voice.worker"
        assert claims.raw["session_id"] == str(voice_session.id)
        assert claims.raw["agent_id"] == str(
            voice_agent_version.voice_agent_id
        )
        assert claims.organisation_id == str(voice_session.organisation_id)
        expires = datetime.fromtimestamp(claims.raw["exp"], tz=UTC)
        assert expires - datetime.now(UTC) < timedelta(minutes=30)


def test_minted_credential_authenticates_internal_api(
    db, voice_session, voice_agent_version
):
    with override_settings(**AUTH_SETTINGS):
        minted = Client().post(
            "/api/v1/internal/voice/credentials",
            data={"voice_session_id": str(voice_session.id)},
            **_auth("bootstrap-secret"),
        ).json()["token"]

        response = Client().post(
            f"/api/v1/internal/voice/sessions/{voice_session.id}/events",
            data={
                "event_type": "call.started",
                "source_event_id": "evt-cred-1",
                "occurred_at": datetime.now(UTC).isoformat(),
                "payload": {},
            },
            **_auth(minted),
        )
    assert response.status_code in (200, 202)


def test_credential_rejected_for_other_session(
    db, voice_session, voice_agent_version, organisation
):
    from testkit import factories

    other = factories.VoiceSessionFactory(
        organisation=organisation,
        interaction=voice_session.interaction,
        voice_agent_version=voice_agent_version,
        room_name="room-other-session",
    )
    with override_settings(**AUTH_SETTINGS):
        minted = Client().post(
            "/api/v1/internal/voice/credentials",
            data={"voice_session_id": str(voice_session.id)},
            **_auth("bootstrap-secret"),
        ).json()["token"]

        response = Client().post(
            f"/api/v1/internal/voice/sessions/{other.id}/end",
            data={"reason": "test"},
            **_auth(minted),
        )
    assert response.status_code == 403


def test_forged_credential_rejected(db, voice_session):
    forged = "not.a.token"
    with override_settings(**AUTH_SETTINGS):
        response = Client().post(
            f"/api/v1/internal/voice/sessions/{voice_session.id}/events",
            data={
                "event_type": "call.started",
                "source_event_id": "evt-forged",
                "occurred_at": datetime.now(UTC).isoformat(),
                "payload": {},
            },
            **_auth(forged),
        )
    assert response.status_code in (401, 403)


def test_worker_token_cannot_auth_public_api(db, organisation):
    with override_settings(**AUTH_SETTINGS):
        token, _ = issue_voice_worker_token(
            organisation_id=organisation.id,
            voice_agent_id=organisation.id,
            session_id=organisation.id,
        )
        response = Client().get(
            "/api/v1/agents/presence",
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_X_ORGANISATION_ID=str(organisation.id),
        )
    assert response.status_code in (401, 403)


def test_ended_session_cannot_mint(db, voice_session):
    voice_session.status = VoiceSession.Status.ENDED
    voice_session.save(update_fields=["status"])
    with override_settings(**AUTH_SETTINGS):
        response = Client().post(
            "/api/v1/internal/voice/credentials",
            data={"voice_session_id": str(voice_session.id)},
            **_auth("bootstrap-secret"),
        )
    assert response.status_code == 400
    assert "not live" in response.json()["detail"]