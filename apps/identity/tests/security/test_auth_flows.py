"""Security tests for login, MFA, API keys, privilege and suspend flows."""

from __future__ import annotations

import pyotp
import pytest
from django.test import Client, override_settings

from apps.audit.models import SecurityAuditEvent
from apps.developer.models import APIKey
from apps.identity.models import OrganisationMembership, UserSessionToken
from apps.identity.services.session import ensure_mfa_secret
from testkit import factories
from testkit.tokens import issue_hs256_token

pytestmark = pytest.mark.security

SECRET = "auth-flows-test-secret"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)


def _auth_headers(user, organisation) -> dict[str, str]:
    token = issue_hs256_token(
        subject=str(user.pk),
        organisation_id=str(organisation.id),
        secret=SECRET,
    )
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


@override_settings(**AUTH_SETTINGS)
def test_login_returns_tokens_for_agent_without_mfa(db):
    organisation = factories.OrganisationFactory()
    user = factories.UserFactory(password="secret-pass")
    factories.MembershipFactory(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.AGENT,
    )

    response = Client().post(
        "/api/v1/auth/login",
        data={"email": user.email, "password": "secret-pass"},
        content_type="application/json",
    )
    assert response.status_code == 200
    body = response.json()
    assert body["mfa_required"] is False
    assert body["access_token"]
    assert response.cookies.get("kora_refresh")


@override_settings(**AUTH_SETTINGS)
def test_admin_login_requires_mfa_challenge(db):
    organisation = factories.OrganisationFactory()
    user = factories.UserFactory(password="secret-pass")
    ensure_mfa_secret(user)
    factories.MembershipFactory(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.ADMIN,
    )

    response = Client().post(
        "/api/v1/auth/login",
        data={"email": user.email, "password": "secret-pass"},
        content_type="application/json",
    )
    assert response.status_code == 200
    body = response.json()
    assert body["mfa_required"] is True
    assert body["temp_token"]
    assert not body["access_token"]

    # Temp MFA token cannot call protected routes
    me = Client().get(
        "/api/v1/auth/me",
        HTTP_AUTHORIZATION=f"Bearer {body['temp_token']}",
    )
    assert me.status_code == 401

    totp = pyotp.TOTP(user.mfa_secret)
    challenge = Client().post(
        "/api/v1/auth/mfa/challenge",
        data={"temp_token": body["temp_token"], "totp_code": totp.now()},
        content_type="application/json",
    )
    assert challenge.status_code == 200
    assert challenge.json()["access_token"]
    assert challenge.cookies.get("kora_refresh")


@override_settings(**AUTH_SETTINGS)
def test_api_key_authenticates_as_service(db):
    organisation = factories.OrganisationFactory()
    _, plaintext = APIKey.generate(
        organisation=organisation,
        name="test",
        scopes=["interactions:read"],
    )
    response = Client().get(
        "/api/v1/auth/me",
        HTTP_AUTHORIZATION=f"Bearer {plaintext}",
    )
    assert response.status_code == 200
    body = response.json()
    assert body["is_service"] is True
    assert body["organisation_id"] == str(organisation.id)
    assert "interactions:read" in body["permissions"]


@override_settings(**AUTH_SETTINGS)
def test_agent_cannot_invite_users(db):
    organisation = factories.OrganisationFactory()
    user = factories.UserFactory()
    factories.MembershipFactory(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.AGENT,
    )
    response = Client().post(
        "/api/v1/organisations/me/users/invite",
        data={
            "email": "new@example.com",
            "role": "agent",
            "full_name": "New Agent",
        },
        content_type="application/json",
        **_auth_headers(user, organisation),
    )
    assert response.status_code == 403
    assert SecurityAuditEvent.objects.filter(
        action=SecurityAuditEvent.Action.TENANT_ISOLATION_VIOLATION
    ).exists()


@override_settings(**AUTH_SETTINGS)
def test_admin_can_invite_and_suspend(db):
    organisation = factories.OrganisationFactory()
    admin = factories.UserFactory()
    factories.MembershipFactory(
        organisation=organisation,
        user=admin,
        role=OrganisationMembership.Role.ADMIN,
    )
    agent_user = factories.UserFactory()
    membership = factories.MembershipFactory(
        organisation=organisation,
        user=agent_user,
        role=OrganisationMembership.Role.AGENT,
    )

    invite = Client().post(
        "/api/v1/organisations/me/users/invite",
        data={
            "email": "invited@example.com",
            "role": "agent",
            "full_name": "Invited",
        },
        content_type="application/json",
        **_auth_headers(admin, organisation),
    )
    assert invite.status_code == 200
    assert invite.json()["status"] == OrganisationMembership.Status.INVITED

    agent_token = issue_hs256_token(
        subject=str(agent_user.pk),
        organisation_id=str(organisation.id),
        secret=SECRET,
    )
    assert (
        Client()
        .get("/api/v1/auth/me", HTTP_AUTHORIZATION=f"Bearer {agent_token}")
        .status_code
        == 200
    )

    suspend = Client().patch(
        f"/api/v1/organisations/me/users/{membership.id}/suspend",
        **_auth_headers(admin, organisation),
    )
    assert suspend.status_code == 200
    membership.refresh_from_db()
    assert membership.status == OrganisationMembership.Status.SUSPENDED
    assert UserSessionToken.objects.filter(
        user=agent_user, is_revoked=False
    ).count() == 0

    assert (
        Client()
        .get("/api/v1/auth/me", HTTP_AUTHORIZATION=f"Bearer {agent_token}")
        .status_code
        == 401
    )
