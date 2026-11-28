"""The customers list reports the real total and pages past 100 (S23, CMP-30/34)."""

import pytest
from django.test import override_settings

from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "customers-list-pagination-test-secret"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET, AUTH_TOKEN_SECRET=SECRET, AUTH_JWT_ALGORITHM="HS256"
)


@override_settings(**AUTH_SETTINGS)
async def test_customer_list_counts_all_and_serves_page_two(db, organisation):
    for n in range(103):
        await factories.CustomerFactory.create(
            organisation=organisation, display_name=f"Customer {n}"
        )
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=OrganisationMembership.Role.OWNER
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )
    client = AuthenticatedTestAsyncClient(token=token)

    first = await client.get(f"/api/v1/{organisation.id}/customers?page_size=100")
    assert first.status_code == 200
    assert first.json()["count"] == 103
    second = await client.get(
        f"/api/v1/{organisation.id}/customers?page_size=100&page=2"
    )
    assert len(second.json()["items"]) == 3

    searched = await client.get(f"/api/v1/{organisation.id}/customers?q=Customer 10")
    # "Customer 10", "Customer 100".."Customer 102"
    assert searched.json()["count"] == 4
