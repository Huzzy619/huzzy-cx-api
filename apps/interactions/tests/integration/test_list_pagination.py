"""The interactions list reports the real total and pages past 100 (S18, CMP-23)."""

import pytest
from django.test import override_settings

from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "interactions-list-pagination-test-secret"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)


@override_settings(**AUTH_SETTINGS)
async def test_list_counts_every_interaction_and_serves_the_second_page(
    db, organisation, contact_centre, channel_connection
):
    for _ in range(105):
        await factories.InteractionFactory.create(
            organisation=organisation,
            contact_centre=contact_centre,
            channel_connection=channel_connection,
        )
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=OrganisationMembership.Role.OWNER
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )
    client = AuthenticatedTestAsyncClient(token=token)

    first = await client.get(f"/api/v1/{organisation.id}/interactions?page_size=100")
    assert first.status_code == 200
    assert first.json()["count"] == 105
    assert len(first.json()["items"]) == 100

    second = await client.get(
        f"/api/v1/{organisation.id}/interactions?page_size=100&page=2"
    )
    assert second.status_code == 200
    assert len(second.json()["items"]) == 5
    first_ids = {row["id"] for row in first.json()["items"]}
    assert first_ids.isdisjoint({row["id"] for row in second.json()["items"]})
