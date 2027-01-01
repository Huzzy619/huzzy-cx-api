"""High-risk action definitions and support cases over HTTP."""

import pytest

from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = pytest.mark.integration


async def _member(organisation, role=OrganisationMembership.Role.OWNER):
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    client = AuthenticatedTestAsyncClient()

    async def call(method: str, path: str, **params):
        return await client.request(
            method,
            f"/api/v1/{organisation.id}{path}",
            user_id=user.pk,
            organisation_id=organisation.id,
            role=role,
            membership_id=membership.pk,
            **params,
        )

    return call


REFUND = {
    "code": "refund",
    "maximum_amount": "500000",
    "tiers": [
        {"max_amount": "10000", "roles": ["supervisor"]},
        {"max_amount": None, "roles": ["supervisor", "finance"]},
    ],
}


@pytest.mark.django_db
async def test_owners_define_the_approval_policy(organisation):
    call = await _member(organisation)
    created = await call("POST", "/action-definitions", json=REFUND)
    assert created.status_code == 201, created.content
    body = created.json()
    assert body["requires_verified_customer"] is True
    assert body["tiers"][0] == {"max_amount": "10000.00", "roles": ["supervisor"]}

    duplicate = await call("POST", "/action-definitions", json=REFUND)
    assert duplicate.status_code == 400

    updated = await call(
        "PATCH",
        f"/action-definitions/{body['id']}",
        json={"tiers": [{"max_amount": None, "roles": ["finance"]}]},
    )

    assert updated.status_code == 200, updated.content
    assert updated.json()["policy_version"] == 2  # new tiers, new policy

    listed = await call("GET", "/action-definitions")
    assert [row["code"] for row in listed.json()] == ["refund"]


@pytest.mark.django_db
async def test_bad_tiers_are_refused(organisation):
    call = await _member(organisation)

    two_open = {
        **REFUND,
        "tiers": [
            {"max_amount": None, "roles": ["supervisor"]},
            {"max_amount": None, "roles": ["finance"]},
        ],
    }

    assert (await call("POST", "/action-definitions", json=two_open)).status_code == 400
    bad_role = {**REFUND, "tiers": [{"max_amount": None, "roles": ["cashier"]}]}
    assert (await call("POST", "/action-definitions", json=bad_role)).status_code == 400


@pytest.mark.django_db
async def test_agents_cannot_change_the_policy(organisation):
    call = await _member(organisation, role=OrganisationMembership.Role.AGENT)
    refused = await call("POST", "/action-definitions", json=REFUND)
    assert refused.status_code == 403


@pytest.mark.django_db
async def test_support_cases_open_list_and_close(organisation):
    call = await _member(organisation)
    customer = await factories.CustomerFactory.create(organisation=organisation)
    opened = await call(
        "POST",
        "/support-cases",
        json={"subject": "Card not received", "customer_id": str(customer.id)},
    )

    assert opened.status_code == 201, opened.content
    case = opened.json()
    assert case["reference"].startswith("CASE-")
    assert case["status"] == "open" and case["created_via"] == "manual"

    closed = await call(
        "PATCH", f"/support-cases/{case['id']}", json={"status": "resolved"}
    )
    assert closed.json()["status"] == "resolved"

    listed = await call("GET", f"/support-cases?customer_id={customer.id}")
    assert listed.json()["count"] == 1
    assert (await call("GET", "/support-cases?status=open")).json()["count"] == 0

    other = await factories.OrganisationFactory.create()
    stranger = await factories.CustomerFactory.create(organisation=other)
    refused = await call(
        "POST",
        "/support-cases",
        json={"subject": "x", "customer_id": str(stranger.id)},
    )

    assert refused.status_code == 400
