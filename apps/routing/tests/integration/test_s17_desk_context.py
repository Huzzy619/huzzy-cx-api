"""S17: offer context, offer expiry, screen-pop, dispositions, transfer notes."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.interactions.models import InteractionAssignment, InteractionEvent
from apps.routing.services.desk import expire_stale_offers
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "s17-desk-context-secret-32b"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET, AUTH_TOKEN_SECRET=SECRET, AUTH_JWT_ALGORITHM="HS256"
)


@pytest.fixture
def queue(db, organisation, contact_centre):
    return factories.QueueFactory(
        organisation=organisation, contact_centre=contact_centre
    )


async def _client(agent, organisation):
    token = await aissue_hs256_token(
        subject=str(agent.user_id), organisation_id=str(organisation.id), secret=SECRET
    )
    return AuthenticatedTestAsyncClient(token=token)


@override_settings(**AUTH, OFFER_TIMEOUT_SECONDS=45)
async def test_offers_carry_context_before_accept(db, organisation, queue, interaction):
    agent = await factories.AgentProfileFactory.create(organisation=organisation)

    await factories.VoiceSessionFactory.create(
        organisation=organisation,
        interaction=interaction,
        room_name="s17-room",
        decision_trace=[
            {"event": "tool", "summary": "Card blocked after a failed OTP"},
            {"handoff_reason": "refund_over_ai_limit"},
        ],
    )

    offer = await InteractionAssignment.objects.acreate(
        interaction=interaction,
        agent=agent,
        queue=queue,
        status=InteractionAssignment.Status.OFFERED,
    )

    response = await (await _client(agent, organisation)).get(
        f"/api/v1/{organisation.id}/workspace/offers"
    )
    assert response.status_code == 200
    row = response.json()["items"][0]
    assert row["id"] == str(offer.id)
    assert row["handoff_reason"] == "refund over ai limit"
    assert row["summary_line"] == "Card blocked after a failed OTP"
    assert row["verification_state"] == "unknown"
    expires = timezone.datetime.fromisoformat(row["expires_at"])
    assert abs((expires - offer.created_at).total_seconds() - 45) < 1


@override_settings(**AUTH, OFFER_TIMEOUT_SECONDS=45)
async def test_stale_offers_time_out_and_fresh_ones_stay(
    db, organisation, queue, interaction
):
    agent = await factories.AgentProfileFactory.create(organisation=organisation)
    stale = await InteractionAssignment.objects.acreate(
        interaction=interaction,
        agent=agent,
        queue=queue,
        status=InteractionAssignment.Status.OFFERED,
    )

    await InteractionAssignment.objects.filter(pk=stale.pk).aupdate(
        created_at=timezone.now() - timedelta(seconds=90)
    )

    other = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=interaction.contact_centre,
        channel_connection=interaction.channel_connection,
    )

    fresh = await InteractionAssignment.objects.acreate(
        interaction=other,
        agent=agent,
        queue=queue,
        status=InteractionAssignment.Status.OFFERED,
    )

    with patch("apps.routing.services._retry_next", new_callable=AsyncMock):
        expired = await expire_stale_offers()

    assert expired == 1
    await stale.arefresh_from_db()
    await fresh.arefresh_from_db()
    assert stale.status == InteractionAssignment.Status.TIMED_OUT
    assert fresh.status == InteractionAssignment.Status.OFFERED


@override_settings(**AUTH)
async def test_screen_pop_has_verification_state_and_recent_conversations(
    db, organisation, queue, interaction
):
    agent = await factories.AgentProfileFactory.create(organisation=organisation)
    customer = await factories.CustomerFactory.create(organisation=organisation)
    interaction.customer = customer
    interaction.customer_verified = True
    await interaction.asave(update_fields=["customer", "customer_verified"])

    for _ in range(4):
        await factories.InteractionFactory.create(
            organisation=organisation,
            contact_centre=interaction.contact_centre,
            channel_connection=interaction.channel_connection,
            customer=customer,
        )

    pop = await (await _client(agent, organisation)).get(
        f"/api/v1/{organisation.id}/workspace/interactions/{interaction.id}/screen-pop"
    )
    body = pop.json()
    assert body["verification_state"] == "cleared"
    assert len(body["recent_interactions"]) == 3
    assert str(interaction.id) not in {row["id"] for row in body["recent_interactions"]}


@override_settings(**AUTH)
async def test_dispositions_catalog(db, organisation):
    agent = await factories.AgentProfileFactory.create(organisation=organisation)
    response = await (await _client(agent, organisation)).get(
        f"/api/v1/{organisation.id}/workspace/dispositions"
    )
    assert response.status_code == 200
    codes = {row["code"]: row for row in response.json()}
    assert codes["resolved"]["counts_as_resolved"] is True
    assert codes["escalated"]["counts_as_resolved"] is False
    assert all(row["label"] for row in codes.values())


@override_settings(**AUTH)
async def test_warm_transfer_needs_a_note_and_records_it(
    db, organisation, queue, interaction
):
    owner = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=owner, role="owner"
    )
    token = await aissue_hs256_token(
        subject=str(owner.pk), organisation_id=str(organisation.id), secret=SECRET
    )
    client = AuthenticatedTestAsyncClient(token=token)
    url = f"/api/v1/{organisation.id}/interactions/{interaction.id}/transfer"

    missing = await client.post(url, json={"queue_id": str(queue.id), "mode": "warm"})
    assert missing.status_code == 422

    ok = await client.post(
        url,
        json={
            "queue_id": str(queue.id),
            "mode": "warm",
            "handover_note": "Wants a refund of ₦45k",
        },
    )

    assert ok.status_code == 202, ok.content
    event = await InteractionEvent.objects.aget(
        interaction=interaction, event_type="transfer.requested"
    )
    assert event.payload["mode"] == "warm"
    assert event.payload["handover_note"] == "Wants a refund of ₦45k"
    assert event.payload["destination_queue_id"] == str(queue.id)

    cold = await client.post(url, json={"queue_id": str(queue.id)})
    assert cold.status_code == 202
