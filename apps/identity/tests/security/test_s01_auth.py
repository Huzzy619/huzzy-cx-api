"""S01 auth, membership, and session revocation."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pyotp
import pytest
from django.test import Client, override_settings

from apps.common.outbox import OutboxEvent
from apps.developer.models import ServiceAccount
from apps.identity.models import OrganisationMembership, User
from apps.interactions.models import Interaction, InteractionEvent
from apps.interactions.services.foundation import create_initiated_interaction
from testkit import factories
from testkit.tokens import issue_hs256_token

pytestmark = pytest.mark.security

SECRET = "s01-auth-test-secret"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)
PASSWORD = "Str0ng-pass"


def _totp_from_uri(uri: str) -> str:
    secret = parse_qs(urlparse(uri).query)["secret"][0]
    return pyotp.TOTP(secret).now()


def _auth(token: str) -> dict[str, str]:
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


@override_settings(**AUTH_SETTINGS)
def test_register_invite_accept_and_admin_mfa(db):
    client = Client()
    registered = client.post(
        "/api/v1/auth/register",
        data={
            "email": "owner@example.com",
            "password": PASSWORD,
            "full_name": "Ada Owner",
            "organisation_name": "Northstar Financial",
            "country_code": "NG",
        },
        content_type="application/json",
    )
    assert registered.status_code == 200
    body = registered.json()
    assert body["mfa_required"] is True
    assert body["enrollment_required"] is True
    assert body["otpauth_uri"]
    assert not body["access_token"]

    verified = client.post(
        "/api/v1/auth/mfa/verify",
        data={
            "temp_token": body["temp_token"],
            "totp_code": _totp_from_uri(body["otpauth_uri"]),
        },
        content_type="application/json",
    )
    assert verified.status_code == 200
    owner_token = verified.json()["access_token"]
    assert owner_token

    invite = client.post(
        "/api/v1/organisations/me/users/invite",
        data={
            "email": "admin@example.com",
            "role": "admin",
            "full_name": "Alex Admin",
        },
        content_type="application/json",
        **_auth(owner_token),
    )
    assert invite.status_code == 200
    token = invite.json()["invitation_token"]
    assert token

    preview = client.get(f"/api/v1/auth/invitations/{token}")
    assert preview.status_code == 200
    assert preview.json()["email"] == "admin@example.com"
    assert preview.json()["organisation_name"] == "Northstar Financial"

    accepted = client.post(
        "/api/v1/auth/invitations/accept",
        data={"token": token, "password": PASSWORD},
        content_type="application/json",
    )
    assert accepted.status_code == 200
    assert accepted.json()["enrollment_required"] is True

    confirmed = client.post(
        "/api/v1/auth/mfa/verify",
        data={
            "temp_token": accepted.json()["temp_token"],
            "totp_code": _totp_from_uri(accepted.json()["otpauth_uri"]),
        },
        content_type="application/json",
    )
    assert confirmed.status_code == 200
    assert confirmed.json()["access_token"]

    members = client.get(
        "/api/v1/organisations/me/users",
        **_auth(owner_token),
    )
    assert members.status_code == 200
    emails = {row["email"] for row in members.json()}
    assert emails == {"owner@example.com", "admin@example.com"}

    login = Client().post(
        "/api/v1/auth/login",
        data={"email": "admin@example.com", "password": PASSWORD},
        content_type="application/json",
    )
    assert login.status_code == 200
    assert login.json()["mfa_required"] is True
    assert login.json()["enrollment_required"] is False
    assert login.json()["otpauth_uri"] is None

    owner = User.objects.get(email="owner@example.com")
    second = factories.OrganisationFactory(name="Harbour Support")
    factories.MembershipFactory(
        organisation=second,
        user=owner,
        role=OrganisationMembership.Role.ADMIN,
    )
    listing = client.get("/api/v1/auth/organisations", **_auth(owner_token))
    assert listing.status_code == 200
    assert {row["organisation_name"] for row in listing.json()} == {
        "Northstar Financial",
        "Harbour Support",
    }
    switched = client.post(
        "/api/v1/auth/switch-organisation",
        data={"organisation_id": str(second.id)},
        content_type="application/json",
        **_auth(owner_token),
    )
    assert switched.status_code == 200
    assert switched.json()["mfa_required"] is True
    owner.refresh_from_db()
    confirmed_switch = client.post(
        "/api/v1/auth/mfa/verify",
        data={
            "temp_token": switched.json()["temp_token"],
            "totp_code": pyotp.TOTP(owner.mfa_secret).now(),
        },
        content_type="application/json",
    )
    assert confirmed_switch.status_code == 200
    current = client.get(
        "/api/v1/auth/me",
        **_auth(confirmed_switch.json()["access_token"]),
    )
    assert current.status_code == 200
    assert current.json()["organisation_id"] == str(second.id)


@override_settings(**AUTH_SETTINGS)
def test_revoked_access_token_and_reused_refresh_are_rejected(db):
    organisation = factories.OrganisationFactory()
    user = factories.UserFactory(password=PASSWORD)
    factories.MembershipFactory(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.AGENT,
    )
    client = Client()
    login = client.post(
        "/api/v1/auth/login",
        data={"email": user.email, "password": PASSWORD},
        content_type="application/json",
    )
    assert login.status_code == 200
    access = login.json()["access_token"]
    refresh = login.cookies["kora_refresh"].value

    logout = client.post("/api/v1/auth/logout", **_auth(access))
    assert logout.status_code == 200
    assert (
        Client()
        .get("/api/v1/auth/me", **_auth(access))
        .status_code
        == 401
    )

    first = Client()
    first.cookies["kora_refresh"] = refresh
    assert first.post("/api/v1/auth/refresh").status_code == 401

    # A live refresh can be used once. The rotated value must not be replayed.
    fresh = Client()
    fresh_login = fresh.post(
        "/api/v1/auth/login",
        data={"email": user.email, "password": PASSWORD},
        content_type="application/json",
    )
    live_refresh = fresh_login.cookies["kora_refresh"].value
    rotated = fresh.post("/api/v1/auth/refresh")
    assert rotated.status_code == 200
    replay = Client()
    replay.cookies["kora_refresh"] = live_refresh
    assert replay.post("/api/v1/auth/refresh").status_code == 401


@override_settings(**AUTH_SETTINGS)
def test_worker_token_creates_interaction_and_other_tenant_cannot_read_it(db):
    organisation = factories.OrganisationFactory()
    owner = factories.UserFactory()
    factories.MembershipFactory(
        organisation=organisation,
        user=owner,
        role=OrganisationMembership.Role.OWNER,
    )
    account, secret = ServiceAccount.issue(
        organisation,
        "voice",
        ServiceAccount.ServiceType.LIVEKIT_WORKER,
        ["interactions:read"],
    )
    minted = Client().post(
        "/api/v1/internal/auth/token",
        data={"client_id": account.client_id, "client_secret": secret},
        content_type="application/json",
    )
    assert minted.status_code == 200
    body = minted.json()
    assert body["organisation_id"] == str(organisation.id)
    assert body["service_type"] == ServiceAccount.ServiceType.LIVEKIT_WORKER
    assert "interactions:read" in body["scopes"]

    user_token = issue_hs256_token(
        subject=str(owner.pk),
        organisation_id=str(organisation.id),
        secret=SECRET,
    )
    denied = Client().post(
        "/api/v1/internal/interactions/",
        data={"channel": "voice", "direction": "inbound"},
        content_type="application/json",
        **_auth(user_token),
    )
    assert denied.status_code == 403

    created = Client().post(
        "/api/v1/internal/interactions/",
        data={
            "channel": "voice",
            "direction": "inbound",
            "customer_ref": "cust-1",
            "metadata": {"source": "s01"},
        },
        content_type="application/json",
        **_auth(body["access_token"]),
    )
    assert created.status_code == 200
    created_body = created.json()
    assert created_body["status"] == Interaction.Status.INITIATED
    assert created_body["correlation_id"].startswith("corr_")
    interaction = Interaction.objects.get(id=created_body["id"])
    assert InteractionEvent.objects.filter(interaction=interaction).count() == 1
    assert OutboxEvent.objects.filter(
        aggregate_id=interaction.id,
        event_type="interaction.initiated",
    ).exists()

    appended = Client().post(
        f"/api/v1/internal/interactions/{interaction.id}/events",
        data={"event_type": "note.added", "actor": "worker", "payload": {"text": "hi"}},
        content_type="application/json",
        **_auth(body["access_token"]),
    )
    assert appended.status_code == 200
    assert InteractionEvent.objects.filter(interaction=interaction).count() == 2

    illegal = Client().patch(
        f"/api/v1/internal/interactions/{interaction.id}/status",
        data={"status": Interaction.Status.COMPLETED},
        content_type="application/json",
        **_auth(body["access_token"]),
    )
    assert illegal.status_code == 409
    interaction.refresh_from_db()
    assert interaction.status == Interaction.Status.INITIATED

    other = factories.OrganisationFactory()
    outsider = factories.UserFactory()
    factories.MembershipFactory(
        organisation=other,
        user=outsider,
        role=OrganisationMembership.Role.OWNER,
    )
    outsider_token = issue_hs256_token(
        subject=str(outsider.pk),
        organisation_id=str(other.id),
        secret=SECRET,
    )
    hidden = Client().get(
        f"/api/v1/interactions/{interaction.id}",
        **_auth(outsider_token),
    )
    assert hidden.status_code == 404

    other_account, other_secret = ServiceAccount.issue(
        other,
        "voice-b",
        ServiceAccount.ServiceType.LIVEKIT_WORKER,
        ["interactions:read"],
    )
    other_mint = Client().post(
        "/api/v1/internal/auth/token",
        data={
            "client_id": other_account.client_id,
            "client_secret": other_secret,
        },
        content_type="application/json",
    )
    missed = Client().patch(
        f"/api/v1/internal/interactions/{interaction.id}/status",
        data={"status": Interaction.Status.IN_PROGRESS},
        content_type="application/json",
        **_auth(other_mint.json()["access_token"]),
    )
    assert missed.status_code == 404


@override_settings(**AUTH_SETTINGS)
def test_outbox_failure_rolls_back_interaction(db, monkeypatch):
    organisation = factories.OrganisationFactory()
    account, _secret = ServiceAccount.issue(
        organisation,
        "voice",
        ServiceAccount.ServiceType.CELERY_PIPELINE,
        [],
    )

    def explode(**kwargs):
        raise RuntimeError("outbox insert failed")

    monkeypatch.setattr(
        "apps.interactions.services.foundation.write_outbox_event",
        explode,
    )
    from apps.common.security import SecurityContext

    context = SecurityContext(
        user_id=None,
        organisation_id=str(organisation.id),
        membership_id=None,
        role="service_account",
        is_service=True,
    )
    with pytest.raises(RuntimeError, match="outbox insert failed"):
        create_initiated_interaction(
            context=context,
            channel="voice",
            direction="inbound",
            customer_ref="rollback",
        )
    assert not Interaction.objects.filter(customer_ref="rollback").exists()
    assert not InteractionEvent.objects.filter(
        payload__status=Interaction.Status.INITIATED,
        organisation=organisation,
    ).exists()
    assert account.client_id
