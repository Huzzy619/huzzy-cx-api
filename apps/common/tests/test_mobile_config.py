"""GET /api/v1/mobile/config (MOB-BE-04)."""

import pytest
from django.test import override_settings

from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

SECRET = "mobile-config-test-secret"
CONFIG = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    MOBILE_MIN_VERSION={"ios": "1.3.0", "android": "1.1.0"},
    MOBILE_STORE_URLS={
        "ios": "https://apps.example/kora",
        "android": "https://play.example/kora",
    },
    MOBILE_FEATURE_FLAGS={"calling": True, "passkeys": 0},
    MOBILE_KILL_SWITCHES=["campaigns"],
    MOBILE_POLLING_SECONDS={"queue_metrics": 15},
    MOBILE_SUPPORT_LINKS={"help": "https://help.example"},
)
OLD_IOS = {"X-Kora-Client": "mobile/1.0.0 (ios)"}


@override_settings(**CONFIG)
async def test_signed_out_and_outdated_app_gets_only_the_minimum(db):
    response = await AuthenticatedTestAsyncClient().get(
        "/api/v1/mobile/config", headers=OLD_IOS
    )
    assert response.status_code == 200  # exempt from 426

    assert response.json() == {
        "min_version": {"ios": "1.3.0", "android": "1.1.0"},
        "store_url": "https://apps.example/kora",
        "signed_in": False,
        "flags": {},
        "kill_switches": [],
        "polling_seconds": {},
        "support": {},
    }


@override_settings(**CONFIG)
async def test_signed_in_app_gets_flags_and_links(db):
    organisation = await factories.OrganisationFactory.create()
    user = await factories.UserFactory.create(password="secret-pass")
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=OrganisationMembership.Role.AGENT
    )
    client = AuthenticatedTestAsyncClient()
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": "secret-pass"},
        headers={"X-Kora-Client": "mobile/2.0.0 (android)"},
    )

    token = login.json()["access_token"]
    body = (
        await client.get(
            "/api/v1/mobile/config",
            token=token,
            headers={"X-Kora-Client": "mobile/2.0.0 (android)"},
        )
    ).json()

    assert body["signed_in"] is True
    assert body["store_url"] == "https://play.example/kora"
    assert body["flags"] == {"calling": True, "passkeys": False}
    assert body["kill_switches"] == ["campaigns"]
    assert body["polling_seconds"] == {"queue_metrics": 15}
    assert body["support"] == {"help": "https://help.example"}


@override_settings(**CONFIG)
async def test_bad_token_falls_back_to_the_public_answer(db):
    response = await AuthenticatedTestAsyncClient().get(
        "/api/v1/mobile/config", token="not-a-jwt"
    )
    assert response.status_code == 200
    assert response.json()["signed_in"] is False


pytestmark = pytest.mark.django_db
