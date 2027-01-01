"""S19: the supervisor floor snapshot (SPACE-40–43)."""

from datetime import timedelta

import pytest
from asgiref.sync import async_to_sync
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.agents.presence import PresenceStatus, set_presence
from apps.interactions.models import Interaction, InteractionAssignment
from apps.routing.services.floor import floor_metrics
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "s19-floor-test-secret-32-bytes"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET, AUTH_TOKEN_SECRET=SECRET, AUTH_JWT_ALGORITHM="HS256"
)


@override_settings(**AUTH)
async def test_floor_reports_queues_people_and_live_conversations(
    db, organisation, contact_centre, channel_connection
):
    queue = await factories.QueueFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        name="Cards",
        max_wait_seconds=30,
    )

    agent = await factories.AgentProfileFactory.create(organisation=organisation)
    await set_presence(
        organisation_id=organisation.id,
        agent_id=agent.id,
        status=PresenceStatus.AVAILABLE,
    )

    async def conversation(**kwargs):
        return await factories.InteractionFactory.create(
            organisation=organisation,
            contact_centre=contact_centre,
            channel_connection=channel_connection,
            queue=queue,
            **kwargs,
        )

    now = timezone.now()
    waiting_old = await conversation(status=Interaction.Status.QUEUED)
    waiting_new = await conversation(status=Interaction.Status.QUEUED)
    for interaction, age in ((waiting_old, 100), (waiting_new, 10)):
        offer = await InteractionAssignment.objects.acreate(
            interaction=interaction,
            agent=agent,
            queue=queue,
            status=InteractionAssignment.Status.OFFERED,
        )
        await InteractionAssignment.objects.filter(pk=offer.pk).aupdate(
            created_at=now - timedelta(seconds=age)
        )

    # Decided today: one answered within 30s (in SLA), one timed out (out of SLA).
    live = await conversation(
        status=Interaction.Status.IN_PROGRESS, started_at=now - timedelta(minutes=4)
    )
    fast = await InteractionAssignment.objects.acreate(
        interaction=live,
        agent=agent,
        queue=queue,
        status=InteractionAssignment.Status.ACCEPTED,
    )

    await InteractionAssignment.objects.filter(pk=fast.pk).aupdate(
        created_at=now - timedelta(seconds=40), assigned_at=now - timedelta(seconds=30)
    )
    slow_interaction = await conversation(
        status=Interaction.Status.ABANDONED, ended_at=now
    )
    await InteractionAssignment.objects.acreate(
        interaction=slow_interaction,
        agent=agent,
        queue=queue,
        status=InteractionAssignment.Status.TIMED_OUT,
    )

    ai_only = await conversation(
        status=Interaction.Status.ACTIVE, started_at=now - timedelta(minutes=1)
    )

    owner = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=owner, role="owner"
    )
    token = await aissue_hs256_token(
        subject=str(owner.pk), organisation_id=str(organisation.id), secret=SECRET
    )
    response = await AuthenticatedTestAsyncClient(token=token).get(
        f"/api/v1/{organisation.id}/workspace/floor"
    )
    assert response.status_code == 200, response.content
    floor = response.json()

    cards = next(q for q in floor["queues"] if q["name"] == "Cards")
    assert cards["waiting"] == 2
    assert 95 <= cards["oldest_wait_seconds"] <= 110
    assert cards["service_level"] == 50  # 1 of 2 decided offers answered within 30s
    assert cards["abandoned_today"] == 1
    assert floor["kpis"]["waiting"] == 2

    person = next(p for p in floor["people"] if p["agent_id"] == str(agent.id))
    assert person["presence"] == "available"

    live_ids = {row["interaction_id"]: row for row in floor["live"]}
    assert live_ids[str(live.id)]["handled_by"] == "person"
    assert live_ids[str(ai_only.id)]["handled_by"] == "ai"
    assert live_ids[str(waiting_old.id)]["handled_by"] == "waiting"
    assert str(slow_interaction.id) not in live_ids
    assert floor["kpis"]["ai_live"] == 1


@override_settings(**AUTH)
async def test_agents_cannot_open_the_floor(db, organisation):
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role="agent"
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )
    response = await AuthenticatedTestAsyncClient(token=token).get(
        f"/api/v1/{organisation.id}/workspace/floor"
    )
    assert response.status_code == 403


async def _busy_floor(queues: int):
    organisation = await factories.OrganisationFactory.create()
    centre = await factories.ContactCentreFactory.create(organisation=organisation)
    channel = await factories.ChannelConnectionFactory.create(
        organisation=organisation, contact_centre=centre
    )
    now = timezone.now()
    for n in range(queues):
        queue = await factories.QueueFactory.create(
            organisation=organisation,
            contact_centre=centre,
            name=f"Queue {n}",
            max_wait_seconds=10 * n,
        )

        first = await factories.AgentProfileFactory.create(organisation=organisation)
        second = await factories.AgentProfileFactory.create(organisation=organisation)

        interaction = await factories.InteractionFactory.create(
            organisation=organisation,
            contact_centre=centre,
            channel_connection=channel,
            queue=queue,
            status=Interaction.Status.IN_PROGRESS,
        )
        # Handed over: answered after 15 s by the first, then taken by the second.
        for agent, age in ((first, 60), (second, 20)):
            taken = await InteractionAssignment.objects.acreate(
                interaction=interaction, agent=agent, queue=queue, status="accepted"
            )
            created = now - timedelta(seconds=age)
            await InteractionAssignment.objects.filter(pk=taken.pk).aupdate(
                created_at=created, assigned_at=created + timedelta(seconds=15)
            )

    return organisation, second


@pytest.mark.django_db
def test_the_floor_costs_the_same_for_any_number_of_queues():
    # Sync test: queries are only captured outside the event loop.
    counts = []
    for queues in (2, 6):
        organisation, last_agent = async_to_sync(_busy_floor)(queues)

        with CaptureQueriesContext(connection) as queries:
            floor = async_to_sync(floor_metrics)(organisation_id=organisation.id)

        counts.append(len(queries))
        # Each queue has its own target: 0 s and 10 s are missed, 20 s is met.
        levels = [row["service_level"] for row in floor["queues"]]
        assert levels == [0, 0, 100, 100, 100, 100][:queues]
        newest = last_agent.membership.user
        assert floor["live"][0]["agent_name"] == (newest.full_name or newest.email)

    assert counts == [5, 5]
