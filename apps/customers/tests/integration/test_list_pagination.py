"""The customers list reports the real total and pages past 100 (S23, CMP-30/34)."""

from datetime import datetime, timedelta
from urllib.parse import urlencode

import pytest
from django.test import override_settings
from django.utils import timezone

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


@override_settings(**AUTH_SETTINGS)
async def test_search_finds_customers_by_reference_and_phone(db, organisation):
    from apps.customers.models import CustomerIdentifier

    adaeze = await factories.CustomerFactory.create(
        organisation=organisation,
        display_name="Adaeze Okafor",
        external_reference="CRM-1001",
    )

    await CustomerIdentifier.objects.acreate(
        organisation=organisation,
        customer=adaeze,
        identifier_type=CustomerIdentifier.Type.PHONE,
        normalized_value="+2348031234567",
    )

    await factories.CustomerFactory.create(
        organisation=organisation, display_name="Tola", external_reference="CRM-2"
    )
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=OrganisationMembership.Role.OWNER
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )
    client = AuthenticatedTestAsyncClient(token=token)

    async def names(q):
        response = await client.get(
            f"/api/v1/{organisation.id}/customers?{urlencode({'q': q})}"
        )
        return [row["display_name"] for row in response.json()["items"]]

    assert await names("crm-1001") == ["Adaeze Okafor"]
    assert await names("+2348031234567") == ["Adaeze Okafor"]
    # The same number written another way.
    assert await names("+234 803 123 4567") == ["Adaeze Okafor"]
    assert await names("okafor") == ["Adaeze Okafor"]


@override_settings(**AUTH_SETTINGS)
async def test_customer_list_shows_conversations_and_last_contact(
    db, organisation, contact_centre, channel_connection
):
    """The page needs no request per customer for these two columns."""

    known = await factories.CustomerFactory.create(organisation=organisation)
    new = await factories.CustomerFactory.create(organisation=organisation)
    now = timezone.now()
    for hours in (5, 2, 9):
        await factories.InteractionFactory.create(
            organisation=organisation,
            contact_centre=contact_centre,
            channel_connection=channel_connection,
            customer=known,
            started_at=now - timedelta(hours=hours),
        )

    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=OrganisationMembership.Role.OWNER
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )
    client = AuthenticatedTestAsyncClient(token=token)

    body = (await client.get(f"/api/v1/{organisation.id}/customers")).json()
    rows = {row["id"]: row for row in body["items"]}
    assert rows[str(known.id)]["conversation_count"] == 3
    last = datetime.fromisoformat(rows[str(known.id)]["last_contact_at"])
    assert abs(last - (now - timedelta(hours=2))) < timedelta(seconds=1)
    assert rows[str(new.id)]["conversation_count"] == 0
    assert rows[str(new.id)]["last_contact_at"] is None
