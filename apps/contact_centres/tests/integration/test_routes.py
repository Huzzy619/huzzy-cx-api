"""Contact-centre, queue and channel routes."""

from __future__ import annotations

import pytest

from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


async def _admin_caller(organisation):
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.ADMIN,
    )
    client = AuthenticatedTestAsyncClient()
    base = f"/api/v1/{organisation.id}/contact-centres"

    async def call(method: str, path: str = "", **params):
        return await client.request(
            method,
            f"{base}{path}",
            user_id=user.pk,
            organisation_id=organisation.id,
            role=OrganisationMembership.Role.ADMIN,
            membership_id=membership.pk,
            **params,
        )

    return call


async def test_admin_can_create_and_list_contact_centre():
    organisation = await factories.OrganisationFactory.create()
    call = await _admin_caller(organisation)

    created = await call(
        "POST", json={"name": "Lagos Voice", "timezone": "Africa/Lagos"}
    )
    assert created.status_code == 201, created.content
    centre_id = created.json()["id"]

    listed = await call("GET")
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()["items"]] == [centre_id]

    fetched = await call("GET", f"/{centre_id}")
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "Lagos Voice"

    duplicate = await call(
        "POST", json={"name": "Lagos Voice", "timezone": "Africa/Lagos"}
    )
    assert duplicate.status_code == 400


async def test_queues_and_channels_under_a_centre():
    organisation = await factories.OrganisationFactory.create()
    centre = await factories.ContactCentreFactory.create(organisation=organisation)
    call = await _admin_caller(organisation)

    queue = await call(
        "POST",
        f"/{centre.id}/queues",
        json={
            "name": "Billing",
            "routing_strategy": "round_robin",
            "max_wait_seconds": 30,
        },
    )
    assert queue.status_code == 201, queue.content
    bad_strategy = await call(
        "POST",
        f"/{centre.id}/queues",
        json={"name": "Other", "routing_strategy": "nope", "max_wait_seconds": 30},
    )
    assert bad_strategy.status_code == 400
    queues = await call("GET", f"/{centre.id}/queues")
    assert [q["name"] for q in queues.json()["items"]] == ["Billing"]

    channel = await call(
        "POST",
        f"/{centre.id}/channels",
        json={
            "channel": "voice",
            "provider": "livekit",
            "provider_account_id": "acct",
            "inbound_number": "+2348000000099",
            "credential_reference": "secret://kora/telephony/livekit",
        },
    )
    assert channel.status_code == 201, channel.content
    channels = await call("GET", f"/{centre.id}/channels")
    assert [c["inbound_number"] for c in channels.json()["items"]] == ["+2348000000099"]


async def test_foreign_centre_is_hidden():
    organisation = await factories.OrganisationFactory.create()
    other = await factories.ContactCentreFactory.create()
    call = await _admin_caller(organisation)

    assert (await call("GET", f"/{other.id}")).status_code == 404
    assert (await call("GET", f"/{other.id}/queues")).status_code == 404
