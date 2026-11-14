"""Security tests for tenant-scoped API access."""

from __future__ import annotations

import pytest
from django.test import override_settings

from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.security

SECRET = "tenant-scope-test-secret"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)


async def _get_interaction(interaction, *, token: str):
    return await AuthenticatedTestAsyncClient().get(
        f"/api/v1/{interaction.organisation_id}/interactions/{interaction.id}",
        token=token,
    )


async def _token(user, organisation_id) -> str:
    return await aissue_hs256_token(
        subject=str(user.pk),
        organisation_id=str(organisation_id),
        secret=SECRET,
    )


@override_settings(**AUTH_SETTINGS)
async def test_agent_can_read_own_organisation_interaction(db):
    interaction = await factories.InteractionFactory.create()
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation_id=interaction.organisation_id,
        user=user,
        role=OrganisationMembership.Role.AGENT,
    )

    response = await _get_interaction(
        interaction, token=await _token(user, interaction.organisation_id)
    )

    assert response.status_code == 200
    assert response.json()["id"] == str(interaction.id)


@override_settings(**AUTH_SETTINGS)
async def test_cross_tenant_interaction_is_not_disclosed(db):
    interaction = await factories.InteractionFactory.create()
    outsider = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=await factories.OrganisationFactory.create(),
        user=outsider,
        role=OrganisationMembership.Role.AGENT,
    )

    response = await _get_interaction(
        interaction, token=await _token(outsider, interaction.organisation_id)
    )

    # Membership of the target organisation is required; the resource must not
    # be disclosed to the outsider.
    assert response.status_code in {401, 403, 404}


async def test_unauthenticated_request_is_rejected(db):
    interaction = await factories.InteractionFactory.create()
    response = await _get_interaction(interaction, token="test-token")
    assert response.status_code == 401
