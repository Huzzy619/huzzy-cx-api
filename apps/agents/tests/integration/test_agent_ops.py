"""Integration tests for agent presence API, assignment lifecycle and WebSocket."""

from __future__ import annotations

import asyncio

import pytest
from django.test import Client, override_settings

from apps.agents.presence import PresenceStatus, get_presence, set_presence
from apps.interactions.models import InteractionAssignment
from testkit.tokens import issue_hs256_token
from apps.routing.services import request_human_handoff
from apps.workforce.models import AgentProfile
from testkit import factories

pytestmark = pytest.mark.integration

SECRET = "agent-ops-test-secret"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)


def _auth_headers(*, user, organisation_id) -> dict[str, str]:
    token = issue_hs256_token(
        subject=str(user.pk),
        organisation_id=str(organisation_id),
        secret=SECRET,
    )
    return {
        "HTTP_AUTHORIZATION": f"Bearer {token}",
    }


def _make_agent(*, organisation):
    user = factories.UserFactory()
    agent = factories.AgentProfileFactory(organisation=organisation, user=user)
    return user, agent


@override_settings(**AUTH_SETTINGS)
def test_presence_defaults_to_offline_and_can_be_set(db, organisation):
    user, agent = _make_agent(organisation=organisation)

    client = Client()
    response = client.get(
        "/api/v1/agents/presence",
        **_auth_headers(user=user, organisation_id=organisation.id),
    )
    assert response.status_code == 200
    assert response.json()["status"] == PresenceStatus.OFFLINE.value

    response = client.put(
        "/api/v1/agents/presence",
        data={"status": "available"},
        content_type="application/json",
        **_auth_headers(user=user, organisation_id=organisation.id),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == PresenceStatus.AVAILABLE.value
    assert body["within_capacity"] is True


@override_settings(**AUTH_SETTINGS)
def test_disabled_agent_cannot_become_available(db, organisation):
    user, agent = _make_agent(organisation=organisation)
    agent.status = AgentProfile.Status.DISABLED
    agent.save(update_fields=["status"])

    response = Client().put(
        "/api/v1/agents/presence",
        data={"status": "available"},
        content_type="application/json",
        **_auth_headers(user=user, organisation_id=organisation.id),
    )
    assert response.status_code == 200
    assert response.json()["status"] == PresenceStatus.OFFLINE.value


@override_settings(**AUTH_SETTINGS)
def test_assignment_accept_endpoint(db, interaction, queue, organisation):
    user, agent = _make_agent(organisation=organisation)
    set_presence(
        organisation_id=organisation.id,
        agent_id=agent.id,
        status=PresenceStatus.AVAILABLE,
    )
    factories.AgentQueueMembershipFactory(
        organisation=organisation, agent=agent, queue=queue
    )
    outcome = request_human_handoff(interaction=interaction, queue_id=queue.id)
    assert outcome.is_reserved

    response = Client().post(
        f"/api/v1/interactions/{interaction.id}/assignments/"
        f"{outcome.assignment_id}/accept",
        **{
            **_auth_headers(user=user, organisation_id=organisation.id),
            "content_type": "application/json",
        },
    )
    assert response.status_code == 200
    assert response.json()["status"] == InteractionAssignment.Status.ACCEPTED

    interaction.refresh_from_db()
    assert interaction.assigned_agent_id == agent.id


@override_settings(**AUTH_SETTINGS)
def test_assignment_reject_endpoint_offers_next(db, interaction, queue, organisation):
    user, agent = _make_agent(organisation=organisation)
    second_user, second = _make_agent(organisation=organisation)
    set_presence(
        organisation_id=organisation.id,
        agent_id=agent.id,
        status=PresenceStatus.AVAILABLE,
    )
    set_presence(
        organisation_id=organisation.id,
        agent_id=second.id,
        status=PresenceStatus.AVAILABLE,
    )
    factories.AgentQueueMembershipFactory(
        organisation=organisation, agent=agent, queue=queue
    )
    factories.AgentQueueMembershipFactory(
        organisation=organisation, agent=second, queue=queue
    )

    outcome = request_human_handoff(interaction=interaction, queue_id=queue.id)
    offered = InteractionAssignment.objects.get(pk=outcome.assignment_id)
    offering_user = user if offered.agent_id == agent.id else second_user
    other = second if offered.agent_id == agent.id else agent

    response = Client().post(
        f"/api/v1/interactions/{interaction.id}/assignments/"
        f"{outcome.assignment_id}/reject",
        data={"reason": "busy"},
        **{
            **_auth_headers(user=offering_user, organisation_id=organisation.id),
            "content_type": "application/json",
        },
    )
    assert response.status_code == 200
    assert response.json()["status"] == InteractionAssignment.Status.REJECTED

    retry = InteractionAssignment.objects.filter(
        interaction=interaction, status=InteractionAssignment.Status.OFFERED
    ).first()
    assert retry is not None and retry.agent_id == other.id


@override_settings(**AUTH_SETTINGS)
@pytest.mark.django_db(transaction=True)
def test_websocket_sets_presence_and_gets_hello(db, organisation):
    user, agent = _make_agent(organisation=organisation)
    token = issue_hs256_token(
        subject=str(user.pk),
        organisation_id=str(organisation.id),
        secret=SECRET,
    )

    async def _exercise():
        from channels.testing import WebsocketCommunicator

        from apps.agents.consumers import AgentOpsConsumer

        communicator = WebsocketCommunicator(
            AgentOpsConsumer.as_asgi(), f"/ws/agents/?token={token}"
        )
        connected, _ = await communicator.connect(timeout=15)
        assert connected
        hello = await communicator.receive_json_from()
        assert hello["type"] == "agent.hello"
        assert hello["organisation_id"] == str(organisation.id)

        await communicator.send_json_to({"action": "presence.set", "status": "busy"})
        message = await communicator.receive_json_from()
        assert message["type"] == "agent.presence"
        assert message["status"] == PresenceStatus.BUSY.value

        await communicator.disconnect()

    asyncio.run(_exercise())
    from django.db import connections

    connections.close_all()
    assert get_presence(organisation_id=organisation.id, agent_id=agent.id) == (
        PresenceStatus.BUSY
    )


@override_settings(**AUTH_SETTINGS)
@pytest.mark.django_db(transaction=True)
def test_websocket_rejects_bad_token(db, organisation):
    async def _exercise():
        from channels.testing import WebsocketCommunicator

        from apps.agents.consumers import AgentOpsConsumer

        communicator = WebsocketCommunicator(
            AgentOpsConsumer.as_asgi(), "/ws/agents/?token=bogus"
        )
        # AgentOpsConsumer expects the ASGI app w/ proper scope:
        connected, _ = await communicator.connect(timeout=15)
        # A rejected token closes the socket before accept.
        assert connected is False
        await communicator.wait()

    asyncio.run(_exercise())
    from django.db import connections

    connections.close_all()


@pytest.fixture
def queue(db, organisation, contact_centre):
    return factories.QueueFactory(
        organisation=organisation, contact_centre=contact_centre
    )


@pytest.fixture
def interaction(db, organisation, contact_centre, channel_connection):
    return factories.InteractionFactory(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
    )