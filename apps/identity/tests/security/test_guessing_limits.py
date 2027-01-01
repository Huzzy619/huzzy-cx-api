"""Password guessing and account discovery are limited."""

import pytest
from django.core.cache import cache
from django.test import Client, override_settings

from apps.identity.models import OrganisationMembership
from apps.identity.tokens import issue_access_token
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = pytest.mark.security

SECRET = "guessing-limits-test-secret-32byte"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    AUTH_LOGIN_IP_LIMIT=100,
    AUTH_SIGNUP_ATTEMPT_LIMIT=30,
)
PASSWORD = "Str0ng-pass"


@pytest.fixture(autouse=True)
def _clean():
    cache.clear()

    with override_settings(**AUTH):
        yield

    cache.clear()


async def _login(email, password, ip="203.0.113.7"):
    return await AuthenticatedTestAsyncClient().post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
        META={"REMOTE_ADDR": ip},
    )


async def _user():
    user = await factories.UserFactory.create(password=PASSWORD)
    await factories.MembershipFactory.create(user=user)
    return user


async def test_wrong_passwords_for_one_account_are_limited(db):
    user = await _user()
    for _ in range(10):
        assert (await _login(user.email, "wrong")).status_code == 401

    blocked = await _login(user.email.upper(), PASSWORD)
    assert blocked.status_code == 429


async def test_a_stranger_elsewhere_does_not_lock_the_owner_out(db):
    user = await _user()
    for _ in range(12):
        await _login(user.email, "wrong", ip="198.51.100.1")

    assert (await _login(user.email, PASSWORD, ip="203.0.113.7")).status_code == 200


async def test_one_account_attacked_from_many_addresses_is_limited(db):
    user = await _user()
    for n in range(50):
        await _login(user.email, "wrong", ip=f"198.51.100.{n}")

    assert (await _login(user.email, "wrong", ip="192.0.2.9")).status_code == 429


async def test_one_address_trying_many_accounts_is_limited(db):
    for n in range(100):
        await _login(f"nobody{n}@example.com", "wrong")
    assert (await _login("nobody-else@example.com", "wrong")).status_code == 429


async def test_successful_sign_ins_never_count_towards_a_limit(db):
    user = await _user()
    for _ in range(12):
        assert (await _login(user.email, PASSWORD)).status_code == 200


async def test_checking_emails_is_limited(db):
    client = AuthenticatedTestAsyncClient()
    statuses = [
        (
            await client.post(
                "/api/v1/auth/register/check-email",
                json={"email": f"p{n}@example.com"},
                META={"REMOTE_ADDR": "203.0.113.7"},
            )
        ).status_code
        for n in range(31)
    ]

    assert statuses[29] == 200
    assert statuses[30] == 429


def test_the_backoffice_sign_in_is_limited(db):
    client = Client()
    data = {"username": "staff@example.com", "password": "wrong"}
    for _ in range(10):
        assert b"Too many" not in client.post("/admin/login/", data).content

    assert b"Too many attempts" in client.post("/admin/login/", data).content


async def test_a_token_loses_powers_its_role_no_longer_has(db):
    """Scopes are written into the token, but the role decides at every call."""

    member = await factories.MembershipFactory.create(
        role=OrganisationMembership.Role.FINANCE_APPROVER
    )
    client = AuthenticatedTestAsyncClient(
        token=issue_access_token(
            subject=str(member.user_id),
            organisation_id=str(member.organisation_id),
            membership_id=str(member.id),
            role="admin",
            scopes=["developer:keys:manage", "organisations:read"],
        )
    )

    base = f"/api/v1/{member.organisation_id}"
    assert (await client.get(f"{base}/developers/api-keys")).status_code == 403
    assert (await client.get(f"{base}/organisations/me")).status_code == 200
