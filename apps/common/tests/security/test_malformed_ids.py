"""An ID that isn't an ID gets a clear refusal, never a server error."""

import re

import pytest
from django.test import override_settings

from apps.identity.models import OrganisationMembership
from config.api import api
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.security

SECRET = "malformed-ids-test-secret-32-bytes"


def _routes_with_ids():
    for prefix, router in api._routers:
        for path, view in router.path_operations.items():
            full = f"{prefix.rstrip('/')}/{path.lstrip('/')}"
            if not full.startswith("/{org") or full.count("{") < 2:
                continue

            for operation in view.operations:
                for method in operation.methods:
                    yield method, full


async def test_no_route_breaks_on_a_malformed_id(db):
    member = await factories.MembershipFactory.create(
        role=OrganisationMembership.Role.OWNER
    )
    broken = []

    with override_settings(
        AUTH_JWT_SECRET=SECRET, AUTH_TOKEN_SECRET=SECRET, AUTH_JWT_ALGORITHM="HS256"
    ):
        client = AuthenticatedTestAsyncClient(
            token=await aissue_hs256_token(
                subject=str(member.user_id),
                organisation_id=str(member.organisation_id),
                secret=SECRET,
            )
        )

        routes = sorted(set(_routes_with_ids()))
        for method, route in routes:
            organisation, rest = re.match(r"(/\{[^}]+\})(.*)", route).groups()
            path = f"/{member.organisation_id}" + re.sub(
                r"\{[^}]+\}", "not-an-id", rest
            )

            try:
                response = await client.request(method, path, json={})
            except Exception as exc:  # noqa: BLE001 - each one is a finding
                broken.append(f"{method} {route}: {type(exc).__name__}")
                continue

            if response.status_code >= 500 and response.status_code != 503:
                broken.append(f"{method} {route}: {response.status_code}")

    assert len(routes) > 100
    assert not broken, "\n".join(broken)
