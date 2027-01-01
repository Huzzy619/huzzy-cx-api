"""M12: home-screen widget summaries (research/mobile/sprints/M12, MOB-BE-53)."""

import json
from datetime import timedelta

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.identity.models import OrganisationMembership
from apps.interactions.models import InteractionAssignment
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

SECRET = "m12-widgets-test-secret-32-bytes!"
Role = OrganisationMembership.Role
# Anything that would identify a customer must never reach a widget.
CUSTOMER = "Adaeze Okafor"


@pytest.fixture(autouse=True)
def _env():
    with override_settings(
        AUTH_JWT_SECRET=SECRET,
        AUTH_TOKEN_SECRET=SECRET,
        AUTH_JWT_ALGORITHM="HS256",
        BILLING_LOW_BALANCE_THRESHOLD=100,
    ):
        yield


async def _person(organisation, role):
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )

    return membership, AuthenticatedTestAsyncClient(token=token)


def _path(organisation, kind, **query):
    extra = "".join(f"&{key}={value}" for key, value in query.items())
    return f"/api/v1/{organisation.id}/mobile/widgets/summary?kind={kind}{extra}"


async def _waiting_customer(organisation, contact_centre, channel_connection, queue):
    customer = await factories.CustomerFactory.create(
        organisation=organisation, display_name=CUSTOMER
    )
    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        queue=queue,
        customer=customer,
    )

    offer = await InteractionAssignment.objects.acreate(
        interaction=interaction,
        queue=queue,
        status=InteractionAssignment.Status.OFFERED,
    )

    await InteractionAssignment.objects.filter(pk=offer.pk).aupdate(
        created_at=timezone.now() - timedelta(minutes=3)
    )

    return interaction


async def test_supervisor_queue_widget_is_small_and_has_no_customer(
    organisation, contact_centre, channel_connection
):
    quiet = await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre, name="Sales"
    )

    busy = await factories.QueueFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        name="Billing",
        max_wait_seconds=60,
    )

    await _waiting_customer(organisation, contact_centre, channel_connection, busy)
    _, client = await _person(organisation, Role.SUPERVISOR)

    response = await client.get(_path(organisation, "queue"))

    assert response.status_code == 200, response.content
    assert len(response.content) <= 1024
    assert response["Cache-Control"] == "private, max-age=60"
    assert CUSTOMER not in response.content.decode()
    body = response.json()
    assert body["kind"] == "queue"
    # No queue chosen: the one with customers waiting.
    queue = body["queue"]
    assert (queue["queue_name"], queue["waiting"], queue["breaching"]) == (
        "Billing",
        1,
        True,
    )

    assert queue["oldest_wait_seconds"] >= 180

    chosen = await client.get(_path(organisation, "queue", queue_id=quiet.id))
    assert chosen.json()["queue"]["queue_name"] == "Sales"
    assert chosen.json()["queue"]["breaching"] is False


async def test_owner_fleet_widget(organisation):
    _, client = await _person(organisation, Role.OWNER)

    response = await client.get(_path(organisation, "fleet"))

    assert response.status_code == 200, response.content
    assert len(response.content) <= 1024
    fleet = response.json()["fleet"]
    assert set(fleet) == {
        "conversations",
        "ai_resolved_rate",
        "escalated_rate",
        "credits_balance",
        "credits_low",
    }

    assert fleet["credits_low"] is True  # no wallet yet, below the threshold


async def test_agent_day_widget(organisation, contact_centre, channel_connection):
    membership, client = await _person(organisation, Role.AGENT)
    agent = await factories.AgentProfileFactory.create(
        organisation=organisation, membership=membership
    )
    for _ in range(2):
        interaction = await factories.InteractionFactory.create(
            organisation=organisation,
            contact_centre=contact_centre,
            channel_connection=channel_connection,
        )
        await InteractionAssignment.objects.acreate(
            interaction=interaction,
            agent=agent,
            status=InteractionAssignment.Status.ENDED,
            assigned_at=timezone.now(),
        )

    response = await client.get(_path(organisation, "day"))

    assert response.status_code == 200, response.content
    day = response.json()["day"]
    assert day == {"presence": "offline", "handled_today": 2, "open_now": 0}
    assert len(json.dumps(response.json())) <= 1024


async def test_each_widget_checks_its_own_permission(organisation):
    _, agent = await _person(organisation, Role.AGENT)
    _, finance = await _person(organisation, Role.FINANCE_APPROVER)

    assert (await agent.get(_path(organisation, "queue"))).status_code == 403
    assert (await agent.get(_path(organisation, "fleet"))).status_code == 403
    assert (await finance.get(_path(organisation, "day"))).status_code == 403
    assert (await finance.get(_path(organisation, "nonsense"))).status_code == 422
