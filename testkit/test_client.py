"""Self-tests for the authenticated django-ninja test clients."""

from __future__ import annotations

import pytest

from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


async def _member(role=OrganisationMembership.Role.OWNER):
    membership = await factories.MembershipFactory.create(role=role)
    return membership


async def test_mints_token_and_resolves_full_api_path():
    membership = await _member()
    client = AuthenticatedTestAsyncClient()

    response = await client.get(
        f"/api/v1/{membership.organisation_id}/organisations/me",
        user_id=membership.user_id,
        organisation_id=membership.organisation_id,
        membership_id=membership.id,
        role=membership.role,
    )

    assert response.status_code == 200
    assert response.json()["id"] == str(membership.organisation_id)


async def test_api_root_relative_path_is_equivalent():
    membership = await _member()
    client = AuthenticatedTestAsyncClient()

    response = await client.get(
        f"/{membership.organisation_id}/organisations/me",
        user_id=membership.user_id,
        organisation_id=membership.organisation_id,
        membership_id=membership.id,
        role=membership.role,
    )

    assert response.status_code == 200


async def test_path_organisation_must_match_token():
    membership = await _member()
    other = await factories.OrganisationFactory.create()
    client = AuthenticatedTestAsyncClient()

    response = await client.get(
        f"/api/v1/{other.id}/organisations/me",
        user_id=membership.user_id,
        organisation_id=membership.organisation_id,
        membership_id=membership.id,
        role=membership.role,
    )

    assert response.status_code == 404


async def test_missing_token_is_unauthorised():
    organisation = await factories.OrganisationFactory.create()
    client = AuthenticatedTestAsyncClient()

    response = await client.get(f"/api/v1/{organisation.id}/organisations/me")

    assert response.status_code == 401
