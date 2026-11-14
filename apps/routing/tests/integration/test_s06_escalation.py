"""S06: Lua reservation, same-room softphone, screen-pop, wrap-up."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import jwt
import pytest
from django.test import override_settings

from apps.agents.models import WorkspaceClientSession
from apps.agents.presence import PresenceStatus, set_presence
from apps.common.outbox import OutboxEvent
from apps.integrations.models import ToolInvocation
from apps.interactions.models import Interaction, InteractionAssignment
from apps.routing.bridge import remove_ai_participants
from apps.routing.locks import (
    lock_holder,
    presence_key,
    queue_key,
    redis_client,
    reserve_agent,
)
from apps.routing.models import RoutingAttempt
from apps.routing.services import request_human_handoff
from apps.routing.services.desk import accept_offer, wrap_up_interaction
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "s06-desk-secret-key-32b"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    LIVEKIT_API_KEY="devkey",
    LIVEKIT_API_SECRET="secret_dev_key_koracx_32chars_min",
)


async def _agent(organisation, queue):
    agent = await factories.AgentProfileFactory.create(organisation=organisation)
    await factories.AgentQueueMembershipFactory.create(
        organisation=organisation, agent=agent, queue=queue
    )
    await set_presence(
        organisation_id=organisation.id,
        agent_id=agent.id,
        status=PresenceStatus.AVAILABLE,
    )
    return agent


@pytest.fixture
def queue(db, organisation, contact_centre):
    return factories.QueueFactory(
        organisation=organisation, contact_centre=contact_centre
    )


async def test_concurrent_lua_reserves_one_agent():
    agent_id = "s06-race-agent"
    queue_id = "s06-race-queue"
    async with redis_client() as client:
        await client.delete(presence_key(agent_id), queue_key(queue_id))
        await client.hset(presence_key(agent_id), mapping={"state": "available"})
        await client.zadd(queue_key(queue_id), {agent_id: 1})
    results = await asyncio.gather(
        *(
            reserve_agent(
                agent_id=agent_id,
                queue_id=queue_id,
                interaction_id=interaction_id,
            )
            for interaction_id in ("call-a", "call-b")
        )
    )
    assert sum(1 for ok, _reason in results if ok) == 1


@override_settings(**AUTH)
async def test_accept_token_joins_the_same_room(db, organisation, queue, interaction):
    agent = await _agent(organisation, queue)
    interaction.customer_verified = True
    await interaction.asave(update_fields=["customer_verified"])
    await factories.VoiceSessionFactory.create(
        organisation=organisation,
        interaction=interaction,
        room_name="call-s06-room",
    )
    await ToolInvocation.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        tool_name="getTransaction",
        status=ToolInvocation.Status.SUCCESS,
        result_summary={"status": "REVERSED", "password": "nope"},
        idempotency_key="s06-tool-1",
    )
    with patch(
        "apps.routing.screen_pop.publish_workspace_frame", new_callable=AsyncMock
    ) as published:
        outcome = await request_human_handoff(
            interaction=interaction, queue_id=queue.id
        )
    offer = published.call_args.kwargs
    assert offer["frame"] == "offer.created"
    pop_payload = offer["payload"]["screen_pop"]
    assert pop_payload["customer_verified"] is True
    assert pop_payload["tools"][0]["tool_name"] == "getTransaction"
    assert "password" not in pop_payload["tools"][0]["summary"]
    attempt = await RoutingAttempt.objects.aget(interaction=interaction)
    assert attempt.outcome == RoutingAttempt.Outcome.RESERVED
    assert attempt.correlation_id == interaction.correlation_id
    token = await aissue_hs256_token(
        subject=str(agent.user_id),
        organisation_id=str(organisation.id),
        secret=SECRET,
    )
    pop = await AuthenticatedTestAsyncClient(token=token).get(
        f"/api/v1/{organisation.id}/workspace/interactions/{interaction.id}/screen-pop"
    )
    assert pop.status_code == 200
    assert pop.json()["customer_verified"] is True
    assert pop.json()["tools"][0]["tool_name"] == "getTransaction"
    removed: list[str] = []

    def _remove(room_name, identity):
        removed.append(f"{room_name}:{identity}")

    result = await accept_offer(
        assignment_id=outcome.assignment_id,
        agent=agent,
        participants=[
            {"identity": "sip-caller", "kind": "sip"},
            {"identity": "agent-job", "kind": "agent"},
        ],
        remover=_remove,
    )
    claims = jwt.decode(
        result["token"],
        AUTH["LIVEKIT_API_SECRET"],
        algorithms=["HS256"],
        options={"verify_aud": False},
    )
    assert claims["video"]["room"] == "call-s06-room"
    assert claims["video"]["canPublish"] is True
    assert removed == ["call-s06-room:agent-job"]


@override_settings(**AUTH)
async def test_reject_offers_the_next_agent_and_clears_the_lock(
    db, organisation, queue, interaction
):
    first = await _agent(organisation, queue)
    second = await _agent(organisation, queue)
    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)
    assignment = await InteractionAssignment.objects.aget(pk=outcome.assignment_id)
    from apps.routing.services import reject_assignment

    await reject_assignment(assignment=assignment, reason="busy")
    reserved_id = first.id if assignment.agent_id == first.id else second.id
    assert await lock_holder(reserved_id) is None
    retry = await InteractionAssignment.objects.aget(
        interaction=interaction, status=InteractionAssignment.Status.OFFERED
    )
    assert retry.agent_id != assignment.agent_id
    assert await lock_holder(retry.agent_id) == str(interaction.id)


@override_settings(**AUTH)
async def test_wrap_up_completes_and_writes_outbox(
    db, organisation, queue, interaction
):
    agent = await _agent(organisation, queue)
    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)
    with patch(
        "apps.routing.services.desk.drop_ai_from_live_room", new_callable=AsyncMock
    ):
        await accept_offer(assignment_id=outcome.assignment_id, agent=agent)
    finished = await wrap_up_interaction(
        organisation_id=organisation.id,
        interaction_id=interaction.id,
        code="resolved",
        notes="customer confirmed",
    )
    assert finished.status == Interaction.Status.COMPLETED
    assert await OutboxEvent.objects.filter(
        event_type="interaction.wrap_up", aggregate_id=interaction.id
    ).aexists()
    assert await OutboxEvent.objects.filter(
        event_type="interaction.completed", aggregate_id=interaction.id
    ).aexists()


@override_settings(**AUTH)
@pytest.mark.django_db(transaction=True)
async def test_other_organisation_cannot_read_the_desk(
    db, organisation, queue, interaction
):
    agent = await _agent(organisation, queue)
    await request_human_handoff(interaction=interaction, queue_id=queue.id)
    other = await factories.OrganisationFactory.create()
    outsider = await factories.AgentProfileFactory.create(organisation=other)
    token = await aissue_hs256_token(
        subject=str(outsider.user_id),
        organisation_id=str(other.id),
        secret=SECRET,
    )
    response = await AuthenticatedTestAsyncClient(token=token).get(
        f"/api/v1/{organisation.id}/workspace/interactions/{interaction.id}/screen-pop"
    )
    assert response.status_code == 404
    own = await aissue_hs256_token(
        subject=str(agent.user_id),
        organisation_id=str(organisation.id),
        secret=SECRET,
    )

    from channels.testing import WebsocketCommunicator

    from apps.agents.consumers_workspace import WorkspaceConsumer

    desk = WebsocketCommunicator(
        WorkspaceConsumer.as_asgi(), f"/ws/v1/workspace?token={own}"
    )
    stranger = WebsocketCommunicator(
        WorkspaceConsumer.as_asgi(), f"/ws/v1/workspace?token={token}"
    )
    assert (await desk.connect(timeout=15))[0] is True
    assert (await stranger.connect(timeout=15))[0] is True
    await desk.receive_json_from()
    await stranger.receive_json_from()
    from channels.layers import get_channel_layer

    layer = get_channel_layer()
    await layer.group_send(
        f"agent.{agent.id}.workspace",
        {
            "type": "workspace.frame",
            "frame": "offer.created",
            "payload": {"interaction_id": str(interaction.id)},
        },
    )
    offer = await desk.receive_json_from()
    assert offer["type"] == "offer.created"
    assert await stranger.receive_nothing(timeout=0.2)
    await desk.disconnect()
    await stranger.disconnect()

    session = await WorkspaceClientSession.objects.aget(user_id=agent.user_id)
    assert session.disconnected_at is not None


def test_remove_ai_participants_leaves_sip():
    removed = remove_ai_participants(
        "room",
        [
            {"identity": "sip_+234", "kind": "sip"},
            {"identity": "agent-job", "kind": "agent"},
        ],
        remover=lambda _room, identity: identity,
    )
    assert removed == ["agent-job"]
