"""Shared fixtures for developer API and webhook tests."""

import pytest
from django.core.cache import cache
from django.test import override_settings
from ninja.constants import NOT_SET

from apps.common.security import UniversalAuthBearer
from apps.developer.providers import set_webhook_provider
from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.svix import FakeSvixProvider
from testkit.tokens import aissue_hs256_token, issue_hs256_token

SECRET = "developer-api-secret-32bytes-min"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)


@pytest.fixture(autouse=True)
def _auth_settings():
    with override_settings(**AUTH):
        yield


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def fake_svix():
    provider = FakeSvixProvider()
    set_webhook_provider(provider)
    yield provider
    set_webhook_provider(None)


@pytest.fixture
def client():
    return AuthenticatedTestAsyncClient()


def accepts_keys(router, operation) -> bool:
    """Whether an API key gets past this route's sign-in."""

    auth = operation.auth_param
    if auth is NOT_SET:
        auth = router.auth

    callbacks = auth if isinstance(auth, list | tuple) else [auth]
    return any(
        isinstance(a, UniversalAuthBearer) and a.allow_api_keys for a in callbacks
    )


class OrgUser:
    def __init__(self, organisation, user, token):
        self.organisation = organisation
        self.user = user
        self.token = token
        self.headers = {"Authorization": f"Bearer {token}"}

    @property
    def base(self) -> str:
        return f"/api/v1/{self.organisation.id}/developers"


def make_member(role=OrganisationMembership.Role.OWNER, organisation=None):
    organisation = organisation or factories.OrganisationFactory()
    user = factories.UserFactory()
    factories.MembershipFactory(organisation=organisation, user=user, role=role)
    token = issue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )

    return OrgUser(organisation, user, token)


async def amake_member(role=OrganisationMembership.Role.OWNER, organisation=None):
    organisation = organisation or await factories.OrganisationFactory.create()
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )

    return OrgUser(organisation, user, token)


@pytest.fixture
def owner(db):
    return make_member()


@pytest.fixture
def other_owner(db):
    return make_member()
