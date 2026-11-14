"""Security tests for control-plane bearer authentication."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from django.test import override_settings

from apps.identity.models import OrganisationMembership, UserSessionToken
from apps.identity.tokens import hash_token
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.security

SECRET = "unit-test-secret-value"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    AUTH_TOKEN_ALGORITHM="HS256",
)


async def _token(user, organisation, *, secret=SECRET, ttl=600, now=None):
    return await aissue_hs256_token(
        subject=str(user.pk),
        organisation_id=str(organisation.id),
        secret=secret,
        ttl_seconds=ttl,
        now=now,
    )


async def _me(token=None, **params):
    return await AuthenticatedTestAsyncClient().get(
        "/api/v1/auth/me", token=token, **params
    )


@pytest.fixture
def member(db):
    organisation = factories.OrganisationFactory()
    user = factories.UserFactory()
    factories.MembershipFactory(organisation=organisation, user=user)
    return user, organisation


@override_settings(**AUTH_SETTINGS)
async def test_missing_token_is_rejected(db):
    assert (await _me()).status_code == 401


@override_settings(**AUTH_SETTINGS)
async def test_valid_token_resolves_principal(member):
    user, organisation = member
    response = await _me(await _token(user, organisation))
    assert response.status_code == 200
    body = response.json()
    assert body["user_id"] == str(user.pk)
    assert body["organisation_id"] == str(organisation.id)
    assert body["role"] == OrganisationMembership.Role.AGENT


@override_settings(**AUTH_SETTINGS)
async def test_token_signed_with_wrong_secret_is_rejected(member):
    user, organisation = member
    token = await _token(user, organisation, secret="wrong-secret")
    assert (await _me(token)).status_code == 401


@override_settings(**AUTH_SETTINGS)
async def test_expired_token_is_rejected(member):
    user, organisation = member
    past = datetime.now(tz=UTC) - timedelta(hours=2)
    token = await _token(user, organisation, ttl=60, now=past)
    assert (await _me(token)).status_code == 401


@override_settings(**AUTH_SETTINGS)
async def test_token_for_user_without_membership_is_rejected(member):
    _, organisation = member
    outsider = await factories.UserFactory.create()
    token = await _token(outsider, organisation)
    assert (await _me(token)).status_code == 401


@override_settings(**AUTH_SETTINGS)
async def test_token_cannot_select_foreign_organisation(member):
    user, _ = member
    other_org = await factories.OrganisationFactory.create()
    token = await _token(user, other_org)
    assert (await _me(token)).status_code == 401


@override_settings(**AUTH_SETTINGS)
async def test_logout_revokes_refresh_sessions(member):
    user, organisation = member
    token = await _token(user, organisation)
    # Seed a refresh session so logout has something to revoke.
    await UserSessionToken.objects.acreate(
        user=user,
        refresh_token_hash=hash_token("seed-refresh"),
        expires_at=datetime.now(tz=UTC) + timedelta(days=1),
        organisation=organisation,
    )

    revoke = await AuthenticatedTestAsyncClient().post(
        "/api/v1/auth/logout", token=token
    )
    assert revoke.status_code == 200
    assert revoke.json()["status"] == "logged_out"
    assert not await UserSessionToken.objects.filter(
        user=user, is_revoked=False
    ).aexists()


@override_settings(**AUTH_SETTINGS)
async def test_session_user_alone_cannot_access_me(member):
    user, _ = member
    # A Django session (request.user) without a bearer token is not a principal.
    assert (await _me(user=user)).status_code == 401
