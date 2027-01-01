"""Customer routes."""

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


async def _caller_as(organisation, role):
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    client = AuthenticatedTestAsyncClient()

    async def call(method: str, path: str = "", **params):
        return await client.request(
            method,
            f"/api/v1/{organisation.id}/customers{path}",
            user_id=user.pk,
            organisation_id=organisation.id,
            role=role,
            membership_id=membership.pk,
            **params,
        )

    return call, user


async def test_detail_masks_identifiers_and_reveal_is_audited():
    from apps.audit.models import AuditEvent

    organisation = await factories.OrganisationFactory.create()
    call = await _caller(organisation)
    created = await call(
        "POST", json={"display_name": "Ada Obi", "phone": "2348011112222"}
    )
    customer_id = created.json()["id"]

    detail = (await call("GET", f"/{customer_id}")).json()
    [identifier] = detail["identifiers"]
    assert identifier["identifier_type"] == "phone"
    assert "8011112222" not in identifier["masked"]
    assert identifier["masked"].startswith("+234") and identifier["masked"][-2:] == "22"

    supervisor, user = await _caller_as(
        organisation, OrganisationMembership.Role.SUPERVISOR
    )
    revealed = await supervisor(
        "POST",
        f"/{customer_id}/identifiers/{identifier['id']}/reveal",
        headers={"X-Kora-Client": "mobile/1.0.0 (ios)"},
    )

    assert revealed.status_code == 200, revealed.content
    assert revealed.json()["value"] == "+2348011112222"
    assert revealed.headers["Cache-Control"] == "no-store"
    audit = await AuditEvent.objects.aget(action="customer.identifier_revealed")
    assert audit.actor_id == str(user.pk)
    assert audit.resource_id == identifier["id"]
    assert audit.metadata["client"] == "mobile/ios"
    assert "2348011112222" not in str(audit.metadata)


async def test_agents_cannot_reveal_and_other_orgs_get_404():
    organisation = await factories.OrganisationFactory.create()
    call = await _caller(organisation)
    created = await call("POST", json={"phone": "2348011114444"})
    customer_id = created.json()["id"]
    [identifier] = (await call("GET", f"/{customer_id}")).json()["identifiers"]
    path = f"/{customer_id}/identifiers/{identifier['id']}/reveal"

    agent, _ = await _caller_as(organisation, OrganisationMembership.Role.AGENT)
    assert (await agent("POST", path)).status_code == 403

    other = await factories.OrganisationFactory.create()
    outsider, _ = await _caller_as(other, OrganisationMembership.Role.OWNER)
    assert (await outsider("POST", path)).status_code == 404


def test_mask_identifier_shapes():
    from apps.customers.services.customers import mask_identifier

    assert mask_identifier("crm_id", "CRM-778812") == "••••••8812"
    assert mask_identifier("crm_id", "abc") == "•••"
