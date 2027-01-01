"""An invitation can never be used to take an account or outrank its sender."""

import pytest
from django.test import override_settings

from apps.billing.models import BillingCustomerLink
from apps.identity.models import OrganisationMembership, User
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.security

SECRET = "invitation-safety-test-secret-32b"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET, AUTH_TOKEN_SECRET=SECRET, AUTH_JWT_ALGORITHM="HS256"
)
Role = OrganisationMembership.Role
Status = OrganisationMembership.Status
OWN_PASSWORD = "Victims-0wn-pass"
CHOSEN_PASSWORD = "Attack3r-chosen!"


@pytest.fixture(autouse=True)
def _auth_settings():
    with override_settings(**AUTH):
        yield


async def _organisation_with_seats():
    organisation = await factories.OrganisationFactory.create()
    await BillingCustomerLink.objects.acreate(
        organisation=organisation,
        external_customer_id=f"org:{organisation.id}",
        external_subscription_id=f"org:{organisation.id}:default",
        plan_code="kora_enterprise_monthly",
    )
    return organisation


async def _member(role, organisation=None, **membership):
    organisation = organisation or await _organisation_with_seats()
    user = await factories.UserFactory.create(password=OWN_PASSWORD)
    row = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role, **membership
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )

    return row, AuthenticatedTestAsyncClient(token=token)


def _users(organisation_id, path=""):
    return f"/api/v1/{organisation_id}/organisations/me/users{path}"


async def _invite(client, organisation_id, email, role="agent"):
    return await client.post(
        _users(organisation_id, "/invite"),
        json={"email": email, "role": role, "full_name": "Invited Person"},
    )


async def _accept(token, password):
    return await AuthenticatedTestAsyncClient().post(
        "/api/v1/auth/invitations/accept",
        json={"token": token, "password": password, "full_name": "Renamed"},
    )


async def _victim_invited_elsewhere():
    victim, _ = await _member(Role.SUPERVISOR)
    attacker, client = await _member(Role.OWNER)
    user = await User.objects.aget(pk=victim.user_id)
    invite = await _invite(client, attacker.organisation_id, user.email)
    assert invite.status_code == 200, invite.content

    return user, invite.json()["invitation_token"]


async def test_accepting_does_not_replace_an_existing_password(db):
    user, token = await _victim_invited_elsewhere()

    accepted = await _accept(token, CHOSEN_PASSWORD)

    assert accepted.status_code == 401
    name = user.full_name
    await user.arefresh_from_db()
    assert await user.acheck_password(OWN_PASSWORD)
    assert user.full_name == name

    assert (
        await OrganisationMembership.objects.filter(
            user=user, status=Status.ACTIVE
        ).acount()
        == 1
    )


async def test_an_existing_person_joins_with_their_own_password(db):
    user, token = await _victim_invited_elsewhere()

    accepted = await _accept(token, OWN_PASSWORD)

    assert accepted.status_code == 200
    assert accepted.json()["access_token"]

    assert (
        await OrganisationMembership.objects.filter(
            user=user, status=Status.ACTIVE
        ).acount()
        == 2
    )


async def test_guessing_a_password_through_an_invitation_is_limited(db):
    _, token = await _victim_invited_elsewhere()
    statuses = [
        (await _accept(token, f"Wr0ng-guess-{n}")).status_code for n in range(12)
    ]
    assert statuses[0] == 401
    assert statuses[-1] == 429


async def test_a_disabled_account_is_not_switched_back_on(db):
    user, token = await _victim_invited_elsewhere()
    await User.objects.filter(pk=user.pk).aupdate(is_active=False)

    assert (await _accept(token, OWN_PASSWORD)).status_code == 401
    await user.arefresh_from_db()
    assert user.is_active is False


async def test_preview_says_whether_the_person_already_has_an_account(db):
    _, existing = await _victim_invited_elsewhere()
    owner, client = await _member(Role.OWNER)
    fresh = (
        await _invite(client, owner.organisation_id, "brand.new@example.com")
    ).json()["invitation_token"]
    for token, expected in ((existing, True), (fresh, False)):
        preview = await AuthenticatedTestAsyncClient().get(
            f"/api/v1/auth/invitations/{token}"
        )
        assert preview.json()["has_account"] is expected


async def test_a_shared_link_does_not_prove_the_inbox(db):
    """The person who invited also holds the link, so it verifies no address."""

    owner, client = await _member(Role.OWNER)
    invite = await _invite(client, owner.organisation_id, "someone@example.com")
    accepted = await _accept(invite.json()["invitation_token"], CHOSEN_PASSWORD)
    assert accepted.status_code == 200
    user = await User.objects.aget(email="someone@example.com")
    assert user.email_verified_at is None


async def test_an_admin_cannot_invite_an_owner(db):
    admin, client = await _member(Role.ADMIN)
    refused = await _invite(client, admin.organisation_id, "boss@example.com", "owner")
    assert refused.status_code == 403
    assert not await User.objects.filter(email="boss@example.com").aexists()


async def test_an_owner_can_invite_another_owner(db):
    owner, client = await _member(Role.OWNER)
    invite = await _invite(client, owner.organisation_id, "boss@example.com", "owner")
    assert invite.status_code == 200


@pytest.mark.parametrize("status", [Status.INVITED, Status.SUSPENDED])
async def test_an_admin_cannot_reinvite_an_owner_in_another_role(db, status):
    admin, client = await _member(Role.ADMIN)
    owner, _ = await _member(Role.OWNER, admin.organisation, status=status)
    user = await User.objects.aget(pk=owner.user_id)
    refused = await _invite(client, admin.organisation_id, user.email)
    assert refused.status_code == 403
    await owner.arefresh_from_db()
    assert (owner.role, owner.status) == (Role.OWNER, status)


async def test_an_admin_cannot_resend_an_owners_invitation(db):
    admin, client = await _member(Role.ADMIN)
    owner, _ = await _member(Role.OWNER, admin.organisation, status=Status.INVITED)
    refused = await client.post(
        _users(admin.organisation_id, f"/{owner.id}/invite/resend")
    )
    assert refused.status_code == 403


async def test_an_admin_cannot_suspend_an_owner(db):
    admin, client = await _member(Role.ADMIN)
    owner, _ = await _member(Role.OWNER, admin.organisation)
    refused = await client.patch(_users(admin.organisation_id, f"/{owner.id}/suspend"))
    assert refused.status_code == 403
    await owner.arefresh_from_db()
    assert owner.status == Status.ACTIVE


async def test_the_last_owner_cannot_be_suspended(db):
    owner, client = await _member(Role.OWNER)
    path = _users(owner.organisation_id, f"/{owner.id}/suspend")
    assert (await client.patch(path)).status_code == 409

    other, _ = await _member(Role.OWNER, owner.organisation)
    allowed = await client.patch(_users(owner.organisation_id, f"/{other.id}/suspend"))
    assert allowed.status_code == 200


async def test_a_malformed_member_id_is_refused_cleanly(db):
    owner, client = await _member(Role.OWNER)
    for call in (
        client.patch(_users(owner.organisation_id, "/not-an-id/suspend")),
        client.post(_users(owner.organisation_id, "/not-an-id/invite/resend")),
        client.post(
            "/api/v1/auth/switch-organisation", json={"organisation_id": "not-an-id"}
        ),
    ):
        assert (await call).status_code == 422
