"""S19: the supervisor floor snapshot (SPACE-40–43)."""

from datetime import timedelta

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.agents.presence import PresenceStatus, set_presence
from apps.interactions.models import Interaction, InteractionAssignment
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
