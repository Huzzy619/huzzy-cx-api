"""Security tests for login, MFA, API keys, privilege and suspend flows."""

import re
from datetime import timedelta
from unittest import mock

import pytest
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from apps.audit.models import SecurityAuditEvent
from apps.common.outbox import OutboxEvent
from apps.developer.models import APIKey
from apps.identity.models import OneTimeCode, OrganisationMembership, UserSessionToken
from apps.notifications.messaging.email.handlers.console_sender import (
    outbox as email_outbox,
)
from apps.notifications.messaging.listeners.registry import dispatch_event
from apps.organisations.models import Organisation
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.mfa import aenroll_totp, totp_code
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.security

SECRET = "auth-flows-test-secret"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)


def _client() -> AuthenticatedTestAsyncClient:
    return AuthenticatedTestAsyncClient()


async def _token(user, organisation) -> str:
    return await aissue_hs256_token(
        subject=str(user.pk),
        organisation_id=str(organisation.id),
        secret=SECRET,
    )


async def _login(email: str, password: str, client=None):
    return await (client or _client()).post(
        "/api/v1/auth/login", json={"email": email, "password": password}
    )


@override_settings(**AUTH_SETTINGS)
async def test_login_returns_tokens_for_agent_without_mfa(db):
    organisation = await factories.OrganisationFactory.create()
    user = await factories.UserFactory.create(password="secret-pass")
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.AGENT,
    )

    response = await _login(user.email, "secret-pass")
    assert response.status_code == 200
    body = response.json()
    assert body["mfa_required"] is False
    assert body["access_token"]
    assert response.cookies.get("kora_refresh")


@override_settings(**AUTH_SETTINGS)
async def test_admin_without_mfa_is_not_forced_to_enrol(db):
    organisation = await factories.OrganisationFactory.create()
    user = await factories.UserFactory.create(password="secret-pass")
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.OWNER,
    )

    response = await _login(user.email, "secret-pass")
    assert response.status_code == 200
    body = response.json()
    assert body["mfa_required"] is False
    assert body["access_token"]
    assert body["mfa_setup_prompt"] is True


@override_settings(**AUTH_SETTINGS)
async def test_admin_login_requires_mfa_challenge(db):
    organisation = await factories.OrganisationFactory.create()
    user = await factories.UserFactory.create(password="secret-pass")
    secret = await aenroll_totp(user)

    await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.ADMIN,
    )

    response = await _login(user.email, "secret-pass")
    assert response.status_code == 200
    body = response.json()
    assert body["mfa_required"] is True
    assert body["temp_token"]
    assert not body["access_token"]
    assert body["methods"] == ["totp"]
    assert body["default_method"] == "totp"

    # Temp MFA token cannot call protected routes
    me = await _client().get("/api/v1/auth/me", token=body["temp_token"])
    assert me.status_code == 401

    challenge = await _client().post(
        "/api/v1/auth/mfa/challenge",
        json={"temp_token": body["temp_token"], "totp_code": totp_code(secret)},
    )
    assert challenge.status_code == 200
    assert challenge.json()["access_token"]
    assert challenge.cookies.get("kora_refresh")

    # A challenge token completes once.
    reused = await _client().post(
        "/api/v1/auth/mfa/verify",
        json={
            "temp_token": body["temp_token"],
            "method": "totp",
            "code": totp_code(secret, step_offset=1),
        },
    )

    assert reused.status_code == 401


@override_settings(**AUTH_SETTINGS)
async def test_api_key_authenticates_as_service(db):
    organisation = await factories.OrganisationFactory.create()
    await factories.BillingCustomerLinkFactory.create(organisation=organisation)

    _, plaintext = await APIKey.agenerate(
        organisation=organisation,
        name="test",
        scopes=["interactions:read"],
    )

    response = await _client().get("/api/v1/auth/me", token=plaintext)
    assert response.status_code == 200
    body = response.json()
    assert body["is_service"] is True
    assert body["organisation_id"] == str(organisation.id)
    assert "interactions:read" in body["permissions"]


@override_settings(**AUTH_SETTINGS)
async def test_agent_cannot_invite_users(db):
    organisation = await factories.OrganisationFactory.create()
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.AGENT,
    )

    response = await _client().post(
        f"/api/v1/{organisation.id}/organisations/me/users/invite",
        json={
            "email": "new@example.com",
            "role": "agent",
            "full_name": "New Agent",
        },
        token=await _token(user, organisation),
    )

    assert response.status_code == 403
    assert await SecurityAuditEvent.objects.filter(
        action=SecurityAuditEvent.Action.TENANT_ISOLATION_VIOLATION
    ).aexists()


@override_settings(**AUTH_SETTINGS)
async def test_admin_can_invite_and_suspend(db):
    organisation = await factories.OrganisationFactory.create()
    await factories.BillingCustomerLinkFactory.create(organisation=organisation)
    admin = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=admin,
        role=OrganisationMembership.Role.ADMIN,
    )

    agent_user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation,
        user=agent_user,
        role=OrganisationMembership.Role.AGENT,
    )

    admin_token = await _token(admin, organisation)

    invite = await _client().post(
        f"/api/v1/{organisation.id}/organisations/me/users/invite",
        json={
            "email": "invited@example.com",
            "role": "agent",
            "full_name": "Invited",
        },
        token=admin_token,
    )

    assert invite.status_code == 200
    assert invite.json()["status"] == OrganisationMembership.Status.INVITED

    agent_token = await _token(agent_user, organisation)
    me = await _client().get("/api/v1/auth/me", token=agent_token)
    assert me.status_code == 200

    suspend = await _client().patch(
        f"/api/v1/{organisation.id}/organisations/me/users/{membership.id}/suspend",
        token=admin_token,
    )
    assert suspend.status_code == 200
    await membership.arefresh_from_db()
    assert membership.status == OrganisationMembership.Status.SUSPENDED
    assert not await UserSessionToken.objects.filter(
        user=agent_user, is_revoked=False
    ).aexists()

    me = await _client().get("/api/v1/auth/me", token=agent_token)
    assert me.status_code == 401


# --- Recovery, verification, invitations and alerts ----------------------------

MESSAGING = dict(
    AUTH_SETTINGS,
    EMAIL_PROVIDER="console",
    SMS_PROVIDER="console",
    OTP_RESEND_COOLDOWN_SECONDS=0,
    FRONTEND_URL="https://app.kora.test",
)
CODE = "135790"
STRONG = "N3w-Passw0rd!x"


@pytest.fixture
def messaging():
    cache.clear()
    email_outbox.clear()

    with (
        override_settings(**MESSAGING),
        mock.patch(
            "apps.identity.services.factors.otp.generate_code", return_value=CODE
        ),
    ):
        yield email_outbox

    cache.clear()


async def _post(path: str, body: dict, client=None, **params):
    return await (client or _client()).post(path, json=body, **params)


async def _drain(event_type: str) -> list[OutboxEvent]:
    rows = [row async for row in OutboxEvent.objects.filter(event_type=event_type)]
    for row in rows:
        await dispatch_event(row.envelope())

    return rows


async def _member(role=OrganisationMembership.Role.OWNER):
    organisation = await factories.OrganisationFactory.create()
    await factories.BillingCustomerLinkFactory.create(organisation=organisation)
    user = await factories.UserFactory.create(password="secret-pass")
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )

    return user, organisation


def _reset_token(message) -> str:
    match = re.search(r"reset-password\?token=([\w-]+)", message.text)
    assert match, message.text
    return match.group(1)


async def test_forgot_password_is_silent_for_unknown_email(db, messaging):
    response = await _post(
        "/api/v1/auth/password/forgot", {"email": "ghost@example.com"}
    )
    assert response.status_code == 200
    assert response.json()["status"] == "sent"
    assert not messaging


async def test_reset_password_with_link_token(db, messaging):
    user, organisation = await _member()
    await _login(user.email, "secret-pass")
    assert await UserSessionToken.objects.filter(user=user, is_revoked=False).aexists()

    forgot = await _post("/api/v1/auth/password/forgot", {"email": user.email.upper()})
    assert forgot.status_code == 200
    message = messaging[-1]
    assert message.recipient_list == [user.email]
    assert CODE in message.text
    token = _reset_token(message)
    assert not await OneTimeCode.objects.filter(token_hash=token).aexists()

    weak = await _post(
        "/api/v1/auth/password/reset", {"token": token, "new_password": "short"}
    )
    assert weak.status_code >= 400
    reset = await _post(
        "/api/v1/auth/password/reset", {"token": token, "new_password": STRONG}
    )
    assert reset.status_code == 200
    await user.arefresh_from_db()
    assert await user.acheck_password(STRONG)
    assert user.email_verified_at is not None
    assert not await UserSessionToken.objects.filter(
        user=user, is_revoked=False
    ).aexists()
    assert await SecurityAuditEvent.objects.filter(
        actor_id=str(user.id), action=SecurityAuditEvent.Action.PASSWORD_RESET
    ).aexists()

    again = await _post(
        "/api/v1/auth/password/reset", {"token": token, "new_password": STRONG + "1"}
    )
    assert again.status_code >= 400

    [event] = await _drain("auth.password_changed")
    assert CODE not in str(event.payload) and token not in str(event.payload)
    assert "password" in messaging[-1].subject.lower()


async def test_reset_password_with_email_and_code(db, messaging):
    user, _ = await _member()
    await _post("/api/v1/auth/password/forgot", {"email": user.email})
    wrong = await _post(
        "/api/v1/auth/password/reset",
        {"email": user.email, "code": "000000", "new_password": STRONG},
    )
    assert wrong.status_code >= 400
    ok = await _post(
        "/api/v1/auth/password/reset",
        {"email": user.email, "code": CODE, "new_password": STRONG},
    )
    assert ok.status_code == 200
    assert (await _login(user.email, STRONG)).status_code == 200


async def test_register_check_email_reports_availability(db):
    available = await _post(
        "/api/v1/auth/register/check-email",
        {"email": "fresh.owner@northstar.ng"},
    )
    assert available.status_code == 200, available.content
    assert available.json() == {"available": True, "detail": ""}

    user = await factories.UserFactory.create(email="taken@northstar.ng")
    taken = await _post(
        "/api/v1/auth/register/check-email",
        {"email": user.email.upper()},
    )
    assert taken.status_code == 200
    body = taken.json()
    assert body["available"] is False
    assert "already exists" in body["detail"]

    invalid = await _post(
        "/api/v1/auth/register/check-email", {"email": "not-an-email"}
    )
    assert invalid.status_code == 422


async def test_verify_email_after_registration(db, messaging):
    response = await _post(
        "/api/v1/auth/register",
        {
            "email": "founder@northstar.ng",
            "password": STRONG,
            "full_name": "Ada Obi",
            "organisation_name": "Northstar",
            "phone_number": "+2348012345678",
            "country_code": "NG",
        },
    )

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["email_verified"] is False
    assert body["mfa_setup_prompt"] is True
    # Billing is linked to Lago automatically for the new owner, so the receipt
    # address is captured at signup rather than asked for later.
    organisation = await Organisation.objects.aget(name="Northstar")
    assert organisation.billing_email == "founder@northstar.ng"
    assert messaging[-1].recipient_list == ["founder@northstar.ng"]
    assert CODE in messaging[-1].text
    assert "verify-email?email=" in messaging[-1].text

    bad = await _post(
        "/api/v1/auth/email/verify", {"email": "founder@northstar.ng", "code": "111111"}
    )
    assert bad.status_code >= 400
    ok = await _post(
        "/api/v1/auth/email/verify", {"email": "founder@northstar.ng", "code": CODE}
    )
    assert ok.status_code == 200
    me = await _client().get("/api/v1/auth/me", token=body["access_token"])
    assert me.json()["email_verified"] is True

    resend = await _post(
        "/api/v1/auth/email/verify/send", {}, token=body["access_token"]
    )
    assert resend.json()["status"] == "already_verified"


async def test_invite_sends_email_and_resend_rotates_token(db, messaging):
    admin, organisation = await _member(OrganisationMembership.Role.ADMIN)
    token = await _token(admin, organisation)
    invite = await _client().post(
        f"/api/v1/{organisation.id}/organisations/me/users/invite",
        json={
            "email": "new.agent@example.com",
            "role": "agent",
            "full_name": "New Agent",
        },
        token=token,
    )

    assert invite.status_code == 200
    membership = await OrganisationMembership.objects.aget(
        user__email="new.agent@example.com"
    )
    first_token = membership.invitation_token

    await _drain("membership.invited")
    message = messaging[-1]
    assert message.recipient_list == ["new.agent@example.com"]
    assert organisation.name in message.text
    assert first_token in message.text

    await OutboxEvent.objects.filter(event_type="membership.invited").adelete()
    users_path = f"/api/v1/{organisation.id}/organisations/me/users"
    resend_path = f"{users_path}/{membership.id}/invite/resend"
    resend = await _client().post(resend_path, token=token)
    assert resend.status_code == 200
    await membership.arefresh_from_db()
    assert membership.invitation_token != first_token
    await _drain("membership.invited")
    assert membership.invitation_token in messaging[-1].text

    throttled = await _client().post(resend_path, token=token)
    assert throttled.status_code == 429


async def test_expired_invitation_is_gone(db, messaging):
    admin, organisation = await _member(OrganisationMembership.Role.ADMIN)
    await _client().post(
        f"/api/v1/{organisation.id}/organisations/me/users/invite",
        json={"email": "late@example.com", "role": "agent", "full_name": "Late"},
        token=await _token(admin, organisation),
    )

    membership = await OrganisationMembership.objects.aget(
        user__email="late@example.com"
    )
    await OrganisationMembership.objects.filter(pk=membership.pk).aupdate(
        invited_at=timezone.now() - timedelta(days=30)
    )
    preview = await _client().get(
        f"/api/v1/auth/invitations/{membership.invitation_token}"
    )
    assert preview.status_code == 410


async def test_new_device_login_sends_alert(db, messaging):
    user, _ = await _member()
    await _login(user.email, "secret-pass")
    await OutboxEvent.objects.filter(event_type="auth.new_login").adelete()

    await _post(
        "/api/v1/auth/login",
        {"email": user.email, "password": "secret-pass"},
        META={"REMOTE_ADDR": "198.51.100.4"},
        headers={"User-Agent": "Firefox on Windows"},
    )

    events = await _drain("auth.new_login")
    assert events
    assert messaging[-1].recipient_list == [user.email]
    assert "198.51.100.4" in messaging[-1].text
