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


@override_settings(**AUTH_SETTINGS)
async def test_list_views_mine_escalated_and_simulations(
    db, organisation, contact_centre, channel_connection
):
    from apps.contact_centres.models import Queue
    from apps.interactions.models import InteractionAssignment
    from apps.workforce.models import AgentProfile

    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=OrganisationMembership.Role.AGENT
    )
    other_user = await factories.UserFactory.create()
    other_membership = await factories.MembershipFactory.create(
        organisation=organisation,
        user=other_user,
        role=OrganisationMembership.Role.AGENT,
    )

    me = await AgentProfile.objects.acreate(
        membership=membership, organisation=organisation
    )
    them = await AgentProfile.objects.acreate(
        membership=other_membership, organisation=organisation
    )
    queue = await Queue.objects.acreate(
        organisation=organisation, contact_centre=contact_centre, name="Views queue"
    )

    async def make(**kwargs):
        return await factories.InteractionFactory.create(
            organisation=organisation,
            contact_centre=contact_centre,
            channel_connection=channel_connection,
            **kwargs,
        )

    mine = await make()
    theirs = await make()
    offered_only = await make()
    simulation = await make(is_simulation=True)
    await make()  # AI-only, never escalated

    for interaction, agent, status in (
        (mine, me, InteractionAssignment.Status.ENDED),
        (theirs, them, InteractionAssignment.Status.ACCEPTED),
        (offered_only, me, InteractionAssignment.Status.REJECTED),
    ):
        await InteractionAssignment.objects.acreate(
            interaction=interaction, agent=agent, queue=queue, status=status
        )

    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )
    client = AuthenticatedTestAsyncClient(token=token)
    base = f"/api/v1/{organisation.id}/interactions"

    async def ids(view):
        response = await client.get(f"{base}?view={view}&page_size=100")
        assert response.status_code == 200, response.content
        return {row["id"] for row in response.json()["items"]}

    assert await ids("mine") == {str(mine.id)}
    assert await ids("escalated") == {str(mine.id), str(theirs.id)}
    assert await ids("simulations") == {str(simulation.id)}
    assert len(await ids("all")) == 5


@override_settings(**AUTH_SETTINGS)
async def test_list_searches_customer_and_filters_channel_with_lean_rows(
    db, organisation, contact_centre, channel_connection
):
    import json

    from apps.customers.models import Customer, CustomerIdentifier

    ada = await Customer.objects.acreate(
        organisation=organisation, display_name="Ada Obi", external_reference="CRM-1"
    )
    await CustomerIdentifier.objects.acreate(
        organisation=organisation,
        customer=ada,
        identifier_type=CustomerIdentifier.Type.PHONE,
        normalized_value="+2348011112222",
    )

    bola = await Customer.objects.acreate(
        organisation=organisation, display_name="Bola"
    )

    mine = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        customer=ada,
    )

    await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        customer=bola,
    )

    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=OrganisationMembership.Role.OWNER
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )
    client = AuthenticatedTestAsyncClient(token=token)
    base = f"/api/v1/{organisation.id}/interactions"

    for term in ("ada", "crm-1", "+2348011112222"):
        found = (await client.get(base, query_params={"q": term})).json()
        assert [row["id"] for row in found["items"]] == [str(mine.id)], term

    other = (await client.get(base, query_params={"channel": "no-such"})).json()
    assert other["count"] == 0

    rows = (await client.get(base)).json()["items"]
    # Mobile budget (M05): a list row stays under 1 KB.
    assert max(len(json.dumps(row)) for row in rows) < 1024
