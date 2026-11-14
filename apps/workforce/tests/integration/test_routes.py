"""Team and escalation-agent routes."""

from __future__ import annotations

import pytest

from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


async def _caller(organisation):
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation,
        user=user,
        role=OrganisationMembership.Role.ADMIN,
    )
    client = AuthenticatedTestAsyncClient()

    async def call(method: str, path: str, **params):
        return await client.request(
            method,
            f"/api/v1/{organisation.id}/workforce{path}",
            user_id=user.pk,
            organisation_id=organisation.id,
            role=OrganisationMembership.Role.ADMIN,
            membership_id=membership.pk,
            **params,
        )

    return call


async def test_create_team_and_agent_profile():
    organisation = await factories.OrganisationFactory.create()
    agent_user = await factories.UserFactory.create(full_name="Agent One")
    agent_membership = await factories.MembershipFactory.create(
        organisation=organisation,
        user=agent_user,
        role=OrganisationMembership.Role.AGENT,
    )
    call = await _caller(organisation)

    team = await call("POST", "/teams", json={"name": "Tier 2"})
    assert team.status_code == 201, team.content
    teams = await call("GET", "/teams")
    assert [t["name"] for t in teams.json()["items"]] == ["Tier 2"]

    created = await call(
        "POST",
        "/agents",
        json={
            "membership_id": str(agent_membership.pk),
            "team_id": team.json()["id"],
            "max_concurrent_voice": 2,
        },
    )
    assert created.status_code == 201, created.content
    assert created.json()["full_name"] == "Agent One"
    profile_id = created.json()["id"]

    fetched = await call("GET", f"/agents/{profile_id}")
    assert fetched.status_code == 200, fetched.content
    assert fetched.json()["email"] == agent_user.email
    listed = await call("GET", "/agents")
    assert [a["id"] for a in listed.json()["items"]] == [profile_id]

    again = await call(
        "POST", "/agents", json={"membership_id": str(agent_membership.pk)}
    )
    assert again.status_code == 400


async def test_agent_profile_requires_agent_role_and_own_team():
    organisation = await factories.OrganisationFactory.create()
    call = await _caller(organisation)
    supervisor = await factories.MembershipFactory.create(
        organisation=organisation, role=OrganisationMembership.Role.SUPERVISOR
    )
    wrong_role = await call(
        "POST", "/agents", json={"membership_id": str(supervisor.pk)}
    )
    assert wrong_role.status_code == 400

    agent = await factories.MembershipFactory.create(organisation=organisation)
    foreign_team = await factories.TeamFactory.create()
    foreign = await call(
        "POST",
        "/agents",
        json={"membership_id": str(agent.pk), "team_id": str(foreign_team.pk)},
    )
    assert foreign.status_code == 404
