"""Security tests for control-plane bearer authentication."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from django.test import Client, override_settings

from apps.identity.models import UserSessionToken
from apps.identity.tokens import hash_token
from testkit.tokens import issue_hs256_token
from testkit import factories

pytestmark = pytest.mark.security

SECRET = "unit-test-secret-value"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    AUTH_TOKEN_ALGORITHM="HS256",
)


def _token(user, organisation, *, secret=SECRET, ttl=600, now=None, org=True):
    return issue_hs256_token(
        subject=str(user.pk),
        organisation_id=str(organisation.id) if org else None,
        secret=secret,
        ttl_seconds=ttl,
        now=now,
    )


def _get(client, path, token=None):
    headers = {}
    if token is not None:
        headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
    return client.get(path, **headers)


@pytest.fixture
def member(db):
    organisation = factories.OrganisationFactory()
    user = factories.UserFactory()
    factories.MembershipFactory(organisation=organisation, user=user)
    return user, organisation


@override_settings(**AUTH_SETTINGS)
def test_missing_token_is_rejected(db):
    assert _get(Client(), "/api/v1/auth/me").status_code == 401


@override_settings(**AUTH_SETTINGS)
def test_valid_token_resolves_principal(member):
    user, organisation = member
    response = _get(Client(), "/api/v1/auth/me", token=_token(user, organisation))
    assert response.status_code == 200
    body = response.json()
    assert body["user_id"] == str(user.pk)
    assert body["organisation_id"] == str(organisation.id)
    assert body["role"] == factories.MembershipFactory._meta.model.Role.AGENT


@override_settings(**AUTH_SETTINGS)
def test_token_signed_with_wrong_secret_is_rejected(member):
    user, organisation = member
    token = _token(user, organisation, secret="wrong-secret")
    assert _get(Client(), "/api/v1/auth/me", token=token).status_code == 401


@override_settings(**AUTH_SETTINGS)
def test_expired_token_is_rejected(member):
    user, organisation = member
    past = datetime.now(tz=UTC) - timedelta(hours=2)
    token = _token(user, organisation, ttl=60, now=past)
    assert _get(Client(), "/api/v1/auth/me", token=token).status_code == 401


@override_settings(**AUTH_SETTINGS)
def test_token_for_user_without_membership_is_rejected(db, member):
    _, organisation = member
    outsider = factories.UserFactory()
    token = _token(outsider, organisation)
    assert _get(Client(), "/api/v1/auth/me", token=token).status_code == 401


@override_settings(**AUTH_SETTINGS)
def test_token_cannot_select_foreign_organisation(member):
    user, _ = member
    other_org = factories.OrganisationFactory()
    token = _token(user, other_org)
    assert _get(Client(), "/api/v1/auth/me", token=token).status_code == 401


@override_settings(**AUTH_SETTINGS)
def test_logout_revokes_refresh_sessions(member):
    user, organisation = member
    token = _token(user, organisation)
    # Seed a refresh session so logout has something to revoke.
    UserSessionToken.objects.create(
        user=user,
        refresh_token_hash=hash_token("seed-refresh"),
        expires_at=datetime.now(tz=UTC) + timedelta(days=1),
        organisation=organisation,
    )
    client = Client()

    revoke = client.post(
        "/api/v1/auth/logout", HTTP_AUTHORIZATION=f"Bearer {token}"
    )
    assert revoke.status_code == 200
    assert revoke.json()["status"] == "logged_out"
    assert UserSessionToken.objects.filter(user=user, is_revoked=False).count() == 0


@override_settings(**AUTH_SETTINGS)
def test_session_cookie_alone_cannot_access_me(member):
    user, _ = member
    client = Client()
    client.force_login(user)
    assert _get(client, "/api/v1/auth/me").status_code == 401
