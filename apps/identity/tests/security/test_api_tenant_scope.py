"""Security tests for tenant-scoped API access."""

from __future__ import annotations

import pytest
from django.test import Client, override_settings

from apps.identity.models import OrganisationMembership
from testkit.tokens import issue_hs256_token
from testkit import factories

pytestmark = pytest.mark.security

SECRET = "tenant-scope-test-secret"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)


def _auth_headers(*, user, organisation_id) -> dict[str, str]:
    token = issue_hs256_token(
        subject=str(user.pk),
        organisation_id=str(organisation_id),
        secret=SECRET,
    )
    return {
        "HTTP_AUTHORIZATION": f"Bearer {token}",
    }


@override_settings(**AUTH_SETTINGS)
def test_agent_can_read_own_organisation_interaction(db):
    interaction = factories.InteractionFactory()
    user = factories.UserFactory()
    factories.MembershipFactory(
        organisation=interaction.organisation,
        user=user,
        role=OrganisationMembership.Role.AGENT,
    )

    response = Client().get(
        f"/api/v1/interactions/{interaction.id}",
        **_auth_headers(user=user, organisation_id=interaction.organisation_id),
    )

    assert response.status_code == 200
    assert response.json()["id"] == str(interaction.id)


@override_settings(**AUTH_SETTINGS)
def test_cross_tenant_interaction_is_not_disclosed(db):
    interaction = factories.InteractionFactory()
    outsider = factories.UserFactory()
    factories.MembershipFactory(
        organisation=factories.OrganisationFactory(),
        user=outsider,
        role=OrganisationMembership.Role.AGENT,
    )

    response = Client().get(
        f"/api/v1/interactions/{interaction.id}",
        **_auth_headers(user=outsider, organisation_id=interaction.organisation_id),
    )

    # Membership of the target organisation is required; the resource must not
    # be disclosed to the outsider.
    assert response.status_code in {401, 403, 404}


def test_unauthenticated_request_is_rejected(db):
    interaction = factories.InteractionFactory()
    response = Client().get(
        f"/api/v1/interactions/{interaction.id}",
        HTTP_AUTHORIZATION="Bearer test-token",
    )
    assert response.status_code == 401
