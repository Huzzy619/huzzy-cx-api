"""Integration tests for agent presence API, assignment lifecycle and WebSocket."""

import pytest
from channels.testing import WebsocketCommunicator
from django.test import override_settings

from apps.agents.consumers import AgentOpsConsumer
from apps.agents.presence import PresenceStatus, get_presence, set_presence
from apps.common.ws import CloseCode
from apps.interactions.models import InteractionAssignment
from apps.routing.services import request_human_handoff
from apps.workforce.models import AgentProfile
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token
from testkit.ws import open_socket

pytestmark = pytest.mark.integration

SECRET = "agent-ops-test-secret"
AUTH_SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
)


async def _token(*, user, organisation_id) -> str:
    return await aissue_hs256_token(
        subject=str(user.pk),
        organisation_id=str(organisation_id),
        secret=SECRET,
    )


async def _client(*, user, organisation_id) -> AuthenticatedTestAsyncClient:
    return AuthenticatedTestAsyncClient(
        token=await _token(user=user, organisation_id=organisation_id)
    )


async def _make_agent(*, organisation):
    user = await factories.UserFactory.create()
    agent = await factories.AgentProfileFactory.create(
        organisation=organisation, user=user
    )
    return user, agent


async def _available_in_queue(*, organisation, agent, queue) -> None:
    await set_presence(
        organisation_id=organisation.id,
        agent_id=agent.id,
        status=PresenceStatus.AVAILABLE,
    )
    await factories.AgentQueueMembershipFactory.create(
        organisation=organisation, agent=agent, queue=queue
    )


@override_settings(**AUTH_SETTINGS)
async def test_presence_defaults_to_offline_and_can_be_set(db, organisation):
    user, _agent = await _make_agent(organisation=organisation)
    client = await _client(user=user, organisation_id=organisation.id)

    response = await client.get(f"/api/v1/{organisation.id}/agents/presence")
    assert response.status_code == 200
    assert response.json()["status"] == PresenceStatus.OFFLINE.value

    response = await client.put(
        f"/api/v1/{organisation.id}/agents/presence",
        json={"status": "available"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == PresenceStatus.AVAILABLE.value
    assert body["within_capacity"] is True


@override_settings(**AUTH_SETTINGS)
async def test_disabled_agent_cannot_become_available(db, organisation):
    user, agent = await _make_agent(organisation=organisation)
    agent.status = AgentProfile.Status.DISABLED
    await agent.asave(update_fields=["status"])

    client = await _client(user=user, organisation_id=organisation.id)
    response = await client.put(
        f"/api/v1/{organisation.id}/agents/presence",
        json={"status": "available"},
    )
    assert response.status_code == 200
    assert response.json()["status"] == PresenceStatus.OFFLINE.value


@override_settings(**AUTH_SETTINGS)
async def test_assignment_accept_endpoint(db, interaction, queue, organisation):
    user, agent = await _make_agent(organisation=organisation)
    await _available_in_queue(organisation=organisation, agent=agent, queue=queue)
    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)
    assert outcome.is_reserved

    client = await _client(user=user, organisation_id=organisation.id)
    response = await client.post(
        f"/api/v1/{organisation.id}/interactions/{interaction.id}/assignments/"
        f"{outcome.assignment_id}/accept",
        json={},
    )

    assert response.status_code == 200
    assert response.json()["status"] == InteractionAssignment.Status.ACCEPTED

    await interaction.arefresh_from_db()
    assert interaction.assigned_agent_id == agent.id


@override_settings(**AUTH_SETTINGS)
async def test_assignment_reject_endpoint_offers_next(
    db, interaction, queue, organisation
):
    user, agent = await _make_agent(organisation=organisation)
    second_user, second = await _make_agent(organisation=organisation)
    await _available_in_queue(organisation=organisation, agent=agent, queue=queue)
    await _available_in_queue(organisation=organisation, agent=second, queue=queue)

    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)
    offered = await InteractionAssignment.objects.aget(pk=outcome.assignment_id)
    offering_user = user if offered.agent_id == agent.id else second_user
    other = second if offered.agent_id == agent.id else agent

    client = await _client(user=offering_user, organisation_id=organisation.id)
    response = await client.post(
        f"/api/v1/{organisation.id}/interactions/{interaction.id}/assignments/"
        f"{outcome.assignment_id}/reject",
        json={"reason": "busy"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == InteractionAssignment.Status.REJECTED

    retry = await InteractionAssignment.objects.filter(
        interaction=interaction, status=InteractionAssignment.Status.OFFERED
    ).afirst()
    assert retry is not None and retry.agent_id == other.id


@override_settings(**AUTH_SETTINGS)
@pytest.mark.django_db(transaction=True)
async def test_websocket_sets_presence_and_gets_hello(db, organisation):
    user, agent = await _make_agent(organisation=organisation)
    token = await _token(user=user, organisation_id=organisation.id)

    communicator = await open_socket(AgentOpsConsumer.as_asgi(), "/ws/agents/", token)
    hello = await communicator.receive_json_from()
    assert hello["type"] == "agent.hello"
    assert hello["organisation_id"] == str(organisation.id)

    await communicator.send_json_to(
        {"type": "presence.set", "payload": {"status": "busy"}}
    )
    message = await communicator.receive_json_from()
    assert message["type"] == "agent.presence"
    assert message["status"] == PresenceStatus.BUSY.value

    await communicator.disconnect()
    assert (
        await get_presence(organisation_id=organisation.id, agent_id=agent.id)
        == PresenceStatus.BUSY
    )


@override_settings(**AUTH_SETTINGS)
@pytest.mark.django_db(transaction=True)
async def test_websocket_rejects_bad_token(db, organisation):  # noqa: ARG001
    communicator = WebsocketCommunicator(AgentOpsConsumer.as_asgi(), "/ws/agents/")
    connected, _ = await communicator.connect(timeout=15)
    assert connected
    await communicator.send_json_to({"type": "auth", "token": "bogus"})
    error = await communicator.receive_json_from()
    assert error["payload"]["code"] == "unauthenticated"
    closed = await communicator.receive_output(timeout=5)
    assert closed == {"type": "websocket.close", "code": CloseCode.UNAUTHENTICATED}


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
