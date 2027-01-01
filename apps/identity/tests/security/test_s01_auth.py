"""S01 auth, membership, and session revocation."""

from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pyotp
import pytest
from django.test import RequestFactory, override_settings

from apps.audit.repositories import security_audit_event_repository
from apps.common.outbox import OutboxEvent
from apps.developer.models import ServiceAccount
from apps.identity.models import OrganisationMembership, User
from apps.identity.services.people.membership import suspend_member
from apps.interactions.models import Interaction, InteractionEvent
from apps.interactions.services.lifecycle.foundation import create_initiated_interaction
from apps.organisations.models import Organisation
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.mfa import totp_code
from testkit.tokens import aissue_hs256_token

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


def _client() -> AuthenticatedTestAsyncClient:
    return AuthenticatedTestAsyncClient()


@override_settings(**AUTH_SETTINGS)
async def test_register_invite_accept_and_admin_mfa(db):
    client = _client()
    registered = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "owner@example.com",
            "password": PASSWORD,
            "full_name": "Ada Owner",
            "organisation_name": "Northstar Financial",
            "country_code": "NG",
        },
    )

    assert registered.status_code == 200
    body = registered.json()
    # MFA is optional: the owner gets a session and a setup prompt.
    assert body["mfa_required"] is False
    assert body["mfa_setup_prompt"] is True
    owner_token = body["access_token"]
    assert owner_token

    setup = await client.post("/api/v1/auth/me/mfa/totp/setup", token=owner_token)
    assert setup.status_code == 200
    parsed = pyotp.parse_uri(setup.json()["otpauth_uri"])
    assert parsed.secret == setup.json()["secret"]
    assert parsed.issuer == "Kora CX"
    owner_secret = setup.json()["secret"]
    setup_code = _totp_from_uri(setup.json()["otpauth_uri"])
    confirmed_totp = await client.post(
        "/api/v1/auth/me/mfa/totp/confirm",
        json={"code": setup_code},
        token=owner_token,
    )

    assert confirmed_totp.status_code == 200
    organisation = await Organisation.objects.aget(name="Northstar Financial")
    await factories.BillingCustomerLinkFactory.create(organisation=organisation)

    invite = await client.post(
        f"/api/v1/{organisation.id}/organisations/me/users/invite",
        json={
            "email": "admin@example.com",
            "role": "admin",
            "full_name": "Alex Admin",
        },
        token=owner_token,
    )

    assert invite.status_code == 200
    token = invite.json()["invitation_token"]
    assert token

    preview = await client.get(f"/api/v1/auth/invitations/{token}")
    assert preview.status_code == 200
    assert preview.json()["email"] == "admin@example.com"
    assert preview.json()["organisation_name"] == "Northstar Financial"

    accepted = await client.post(
        "/api/v1/auth/invitations/accept",
        json={"token": token, "password": PASSWORD},
    )
    assert accepted.status_code == 200
    assert accepted.json()["mfa_required"] is False
    assert accepted.json()["access_token"]

    members = await client.get(
        f"/api/v1/{organisation.id}/organisations/me/users",
        token=owner_token,
    )
    assert members.status_code == 200
    emails = {row["email"] for row in members.json()["items"]}
    assert emails == {"owner@example.com", "admin@example.com"}

    login = await _client().post(
        "/api/v1/auth/login",
        json={"email": "admin@example.com", "password": PASSWORD},
    )
    assert login.status_code == 200
    assert login.json()["mfa_required"] is False
    assert login.json()["mfa_setup_prompt"] is True

    owner = await User.objects.aget(email="owner@example.com")
    second = await factories.OrganisationFactory.create(name="Harbour Support")
    await factories.MembershipFactory.create(
        organisation=second,
        user=owner,
        role=OrganisationMembership.Role.ADMIN,
    )

    listing = await client.get("/api/v1/auth/organisations", token=owner_token)
    assert listing.status_code == 200
    assert {row["organisation_name"] for row in listing.json()["items"]} == {
        "Northstar Financial",
        "Harbour Support",
    }

    switched = await client.post(
        "/api/v1/auth/switch-organisation",
        json={"organisation_id": str(second.id)},
        token=owner_token,
    )

    assert switched.status_code == 200
    assert switched.json()["mfa_required"] is True
    assert switched.json()["methods"] == ["totp"]

    # The current step was used to confirm setup, so replaying it fails.
    replayed = await client.post(
        "/api/v1/auth/mfa/verify",
        json={
            "temp_token": switched.json()["temp_token"],
            "totp_code": setup_code,
        },
    )

    assert replayed.status_code == 401

    confirmed_switch = await client.post(
        "/api/v1/auth/mfa/verify",
        json={
            "temp_token": switched.json()["temp_token"],
            "totp_code": totp_code(owner_secret, step_offset=1),
        },
    )

    assert confirmed_switch.status_code == 200
    current = await client.get(
        "/api/v1/auth/me",
        token=confirmed_switch.json()["access_token"],
    )
    assert current.status_code == 200
    assert current.json()["organisation_id"] == str(second.id)


@override_settings(**AUTH_SETTINGS)
async def test_revoked_access_token_and_reused_refresh_are_rejected(db):
    organisation = await factories.OrganisationFactory.create()
    user = await factories.UserFactory.create(password=PASSWORD)
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.AGENT,
    )

    client = _client()
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
    )
    assert login.status_code == 200
    access = login.json()["access_token"]
    refresh = login.cookies["kora_refresh"].value

    logout = await client.post("/api/v1/auth/logout", token=access)
    assert logout.status_code == 200
    assert (await _client().get("/api/v1/auth/me", token=access)).status_code == 401

    first = _client()
    first.cookies["kora_refresh"] = refresh
    assert (await first.post("/api/v1/auth/refresh")).status_code == 401

    # A live refresh can be used once. The rotated value must not be replayed.
    fresh = _client()
    fresh_login = await fresh.post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
    )
    live_refresh = fresh_login.cookies["kora_refresh"].value
    rotated = await fresh.post("/api/v1/auth/refresh")
    assert rotated.status_code == 200
    replay = _client()
    replay.cookies["kora_refresh"] = live_refresh
    assert (await replay.post("/api/v1/auth/refresh")).status_code == 401


@override_settings(**AUTH_SETTINGS)
async def test_worker_token_creates_interaction_and_other_tenant_cannot_read_it(db):
    organisation = await factories.OrganisationFactory.create()
    owner = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation,
        user=owner,
        role=OrganisationMembership.Role.OWNER,
    )

    account, secret = await ServiceAccount.aissue(
        organisation,
        "voice",
        ServiceAccount.ServiceType.LIVEKIT_WORKER,
        ["interactions:read"],
    )

    client = _client()
    minted = await client.post(
        "/api/v1/internal/auth/token",
        json={"client_id": account.client_id, "client_secret": secret},
    )
    assert minted.status_code == 200
    body = minted.json()
    assert body["organisation_id"] == str(organisation.id)
    assert body["service_type"] == ServiceAccount.ServiceType.LIVEKIT_WORKER
    assert "interactions:read" in body["scopes"]

    user_token = await aissue_hs256_token(
        subject=str(owner.pk),
        organisation_id=str(organisation.id),
        secret=SECRET,
    )

    denied = await client.post(
        f"/api/v1/{organisation.id}/internal/interactions",
        json={"channel": "voice", "direction": "inbound"},
        token=user_token,
    )

    assert denied.status_code == 403

    created = await client.post(
        f"/api/v1/{organisation.id}/internal/interactions",
        json={
            "channel": "voice",
            "direction": "inbound",
            "customer_ref": "cust-1",
            "metadata": {"source": "s01"},
        },
        token=body["access_token"],
    )

    assert created.status_code == 200
    created_body = created.json()
    assert created_body["status"] == Interaction.Status.INITIATED
    assert created_body["correlation_id"].startswith("corr_")
    interaction = await Interaction.objects.aget(id=created_body["id"])
    assert await InteractionEvent.objects.filter(interaction=interaction).acount() == 1
    assert await OutboxEvent.objects.filter(
        aggregate_id=interaction.id,
        event_type="interaction.initiated",
    ).aexists()

    appended = await client.post(
        f"/api/v1/{organisation.id}/internal/interactions/{interaction.id}/events",
        json={"event_type": "note.added", "actor": "worker", "payload": {"text": "hi"}},
        token=body["access_token"],
    )

    assert appended.status_code == 200
    assert await InteractionEvent.objects.filter(interaction=interaction).acount() == 2

    illegal = await client.patch(
        f"/api/v1/{organisation.id}/internal/interactions/{interaction.id}/status",
        json={"status": Interaction.Status.COMPLETED},
        token=body["access_token"],
    )

    assert illegal.status_code == 409
    await interaction.arefresh_from_db()
    assert interaction.status == Interaction.Status.INITIATED

    other = await factories.OrganisationFactory.create()
    outsider = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=other,
        user=outsider,
        role=OrganisationMembership.Role.OWNER,
    )

    outsider_token = await aissue_hs256_token(
        subject=str(outsider.pk),
        organisation_id=str(other.id),
        secret=SECRET,
    )

    hidden = await client.get(
        f"/api/v1/{organisation.id}/interactions/{interaction.id}",
        token=outsider_token,
    )
    assert hidden.status_code == 404

    other_account, other_secret = await ServiceAccount.aissue(
        other,
        "voice-b",
        ServiceAccount.ServiceType.LIVEKIT_WORKER,
        ["interactions:read"],
    )

    other_mint = await client.post(
        "/api/v1/internal/auth/token",
        json={
            "client_id": other_account.client_id,
            "client_secret": other_secret,
        },
    )

    missed = await client.patch(
        f"/api/v1/{organisation.id}/internal/interactions/{interaction.id}/status",
        json={"status": Interaction.Status.IN_PROGRESS},
        token=other_mint.json()["access_token"],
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
        "apps.interactions.services.lifecycle.foundation.write_outbox_event",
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
        create_initiated_interaction.sync(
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


async def test_a_failed_audit_write_does_not_fail_a_membership_change(db):
    """The change is already committed, so the caller must not see an error."""

    organisation = await factories.OrganisationFactory.create()
    membership = await factories.MembershipFactory.create(organisation=organisation)

    with patch.object(
        security_audit_event_repository,
        "acreate",
        side_effect=RuntimeError("audit store is down"),
    ):
        await suspend_member(
            RequestFactory().post("/"),
            organisation_id=organisation.id,
            actor_id="actor",
            actor_role=OrganisationMembership.Role.OWNER,
            membership_id=membership.id,
        )

    await membership.arefresh_from_db()
    assert membership.status == OrganisationMembership.Status.SUSPENDED
