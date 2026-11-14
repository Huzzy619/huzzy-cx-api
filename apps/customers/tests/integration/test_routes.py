"""Customer routes."""

from __future__ import annotations

import pytest

from apps.customers.models import CustomerIdentifier
from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


async def _caller(organisation):
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.OWNER,
    )
    client = AuthenticatedTestAsyncClient()

    async def call(method: str, path: str = "", **params):
        return await client.request(
            method,
            f"/api/v1/{organisation.id}/customers{path}",
            user_id=user.pk,
            organisation_id=organisation.id,
            role=OrganisationMembership.Role.OWNER,
            membership_id=membership.pk,
            **params,
        )

    return call


async def test_create_list_and_get_customer():
    organisation = await factories.OrganisationFactory.create()
    call = await _caller(organisation)

    created = await call(
        "POST", json={"display_name": "Ada Obi", "phone": "2348011112222"}
    )
    assert created.status_code == 201, created.content
    customer_id = created.json()["id"]
    identifier = await CustomerIdentifier.objects.aget(customer_id=customer_id)
    assert identifier.normalized_value == "+2348011112222"

    listed = await call("GET", query_params={"q": "ada"})
    assert [row["id"] for row in listed.json()["items"]] == [customer_id]

    fetched = await call("GET", f"/{customer_id}")
    assert fetched.status_code == 200
    assert fetched.json()["display_name"] == "Ada Obi"


async def test_duplicate_phone_rolls_back_customer():
    organisation = await factories.OrganisationFactory.create()
    call = await _caller(organisation)
    assert (await call("POST", json={"phone": "+2348011113333"})).status_code == 201

    duplicate = await call(
        "POST", json={"display_name": "Second", "phone": "+2348011113333"}
    )

    assert duplicate.status_code == 400
    listed = await call("GET")
    assert all(row["display_name"] != "Second" for row in listed.json()["items"])


async def test_foreign_customer_is_hidden():
    organisation = await factories.OrganisationFactory.create()
    other = await factories.CustomerFactory.create()
    call = await _caller(organisation)

    assert (await call("GET", f"/{other.id}")).status_code == 404
