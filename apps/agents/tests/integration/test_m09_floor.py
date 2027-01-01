"""M09: the live supervisor floor, SLA alerts, live transcript, digital takeover."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
from asgiref.sync import sync_to_async
from django.test import override_settings
from django.utils import timezone
from livekit.protocol.models import ParticipantInfo

from apps.agents.presence import PresenceStatus, set_presence
from apps.agents.schemas import FloorMetricsOut
from apps.agents.services.intervention import _start_live_transcript
from apps.agents.services.intervention_media import (
    Participant,
    mint_intervention_token,
)
from apps.common.cache import cache
from apps.interactions.models import Interaction, InteractionAssignment
from apps.notifications.models import NotificationInboxItem
from apps.notifications.services.delivery.push import (
    TIME_SENSITIVE,
    classify,
    route_for,
)
from apps.routing import floor_live
from apps.telephony.services.livekit.media_plane import SELF_HOSTED, media_plane
from apps.voice_agents.models import VoiceSession
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

SECRET = "m09-floor-test-secret-of-32-bytes!!"
SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    LIVEKIT_URL="ws://livekit:7880",
    LIVEKIT_PUBLIC_URL="ws://127.0.0.1:7880",
    LIVEKIT_API_KEY="selfkey",
    LIVEKIT_API_SECRET="self-hosted-secret-of-32-chars-minimum",
    LIVEKIT_ROOM_TOKEN_TTL_SECONDS=3600,
)


@pytest.fixture(autouse=True)
def _settings():
    with override_settings(**SETTINGS):
        yield


async def _person(organisation, role):
    user = await factories.UserFactory.create()
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )

    return user, membership, AuthenticatedTestAsyncClient(token=token)


# --- Live floor ---------------------------------------------------------------------


async def test_floor_changes_are_coalesced_into_one_send(db, organisation):
    await sync_to_async(cache.delete)(f"floor:pending:{organisation.id}")

    with patch("workers.interaction_tasks.publish_floor_metrics.apply_async") as send:
        await sync_to_async(floor_live.floor_changed)(organisation.id)
        await sync_to_async(floor_live.floor_changed)(organisation.id)

    send.assert_called_once()
    assert send.call_args.kwargs["countdown"] == floor_live.COALESCE_SECONDS


async def test_queue_metrics_is_the_floor_without_people(
    db, organisation, contact_centre
):
    await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre, name="Tier 2"
    )

    with patch("apps.routing.floor_live.apublish", new=AsyncMock()) as publish:
        await floor_live.publish_metrics(organisation.id)

    group, frame, payload = publish.call_args.args
    assert group == f"org.{organisation.id}.floor"
    assert frame == "queue.metrics"
    metrics = FloorMetricsOut.model_validate(payload)
    assert [queue.name for queue in metrics.queues] == ["Tier 2"]
    assert "people" not in payload


async def test_a_presence_change_reaches_the_floor(db, organisation):
    agent = await factories.AgentProfileFactory.create(organisation=organisation)

    with patch("apps.routing.floor_live.apublish", new=AsyncMock()) as publish:
        await set_presence(
            organisation_id=organisation.id,
            agent_id=agent.id,
            status=PresenceStatus.AVAILABLE,
        )

    group, frame, payload = publish.call_args.args
    assert (group, frame) == (f"org.{organisation.id}.floor", "agent.presence")
    assert payload["agent_id"] == str(agent.id)
    assert payload["presence"] == "available"


def test_only_roles_that_read_the_floor_get_floor_frames():
    assert floor_live.can_watch_floor("supervisor")
    assert floor_live.can_watch_floor("owner")
    assert not floor_live.can_watch_floor("agent")
    assert not floor_live.can_watch_floor(None)


# --- SLA alerts ---------------------------------------------------------------------


async def test_a_breached_queue_alerts_its_supervisors_once(
    db, organisation, contact_centre, channel_connection
):
    queue = await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre, max_wait_seconds=30
    )
    other_queue = await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )

    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        queue=queue,
    )

    offer = await InteractionAssignment.objects.acreate(
        interaction=interaction,
        queue=queue,
        status=InteractionAssignment.Status.OFFERED,
    )

    await InteractionAssignment.objects.filter(pk=offer.pk).aupdate(
        created_at=timezone.now() - timedelta(minutes=2)
    )
    everywhere, _, _ = await _person(organisation, "supervisor")
    elsewhere, membership, _ = await _person(organisation, "supervisor")
    scoped = await factories.AgentProfileFactory.create(
        organisation=organisation, membership=membership
    )
    await factories.AgentQueueMembershipFactory.create(
        organisation=organisation, agent=scoped, queue=other_queue
    )
    await sync_to_async(cache.delete)(f"floor:sla:{queue.id}")

    with patch(
        "apps.notifications.services.delivery.dispatch.deliver_notification",
        new=AsyncMock(),
    ) as deliver:
        assert await floor_live.alert_sla_breaches() == 1
        assert await floor_live.alert_sla_breaches() == 0

    items = [item async for item in NotificationInboxItem.objects.all()]
    assert [item.user_id for item in items] == [everywhere.id]
    assert items[0].payload["event_type"] == "queue.sla_breached"
    assert deliver.await_count == 1
    assert elsewhere.id not in [item.user_id for item in items]


def test_sla_alerts_are_time_sensitive_and_open_the_floor():
    assert classify("queue.sla_breached", None) == TIME_SENSITIVE
    assert (
        route_for("queue.sla_breached", {"queue_id": "q1"}) == "kora://app/supervisor"
    )


# --- Interventions ------------------------------------------------------------------


def test_monitor_tokens_cannot_publish():
    plane = media_plane(SELF_HOSTED)
    token = mint_intervention_token(
        plane=plane, room_name="call-1", identity="supervisor-u1", mode="monitor"
    )
    video = jwt.decode(token, options={"verify_signature": False})["video"]
    assert video.get("canPublish") is False
    assert video.get("hidden") is True


async def _voice_call(organisation, contact_centre, channel_connection):
    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        status=Interaction.Status.IN_PROGRESS,
    )

    version = await factories.VoiceAgentVersionFactory.create()
    await factories.VoiceSessionFactory.create(
        organisation=organisation,
        interaction=interaction,
        voice_agent_version=version,
        room_name=f"call-{interaction.id}",
        status=VoiceSession.Status.ACTIVE,
        media_plane="self_hosted",
    )

    return interaction


def _plane_with(dispatch):
    plane = MagicMock()
    plane.control.return_value = MagicMock(create_agent_dispatch=dispatch)
    return plane


async def test_joining_a_call_a_person_handles_starts_the_transcriber(
    db, organisation, contact_centre, channel_connection
):
    interaction = await _voice_call(organisation, contact_centre, channel_connection)

    media = MagicMock(
        participants=AsyncMock(
            return_value=[
                Participant(identity="sip-caller", kind=ParticipantInfo.Kind.SIP),
                Participant(identity="softphone-a1"),
            ]
        )
    )

    dispatch = AsyncMock()

    with patch("apps.agents.services.intervention.media_for", return_value=media):
        await _start_live_transcript(_plane_with(dispatch), interaction)

    assert dispatch.await_args.kwargs["metadata"]["mode"] == "transcribe"
    assert dispatch.await_args.kwargs["room_name"] == f"call-{interaction.id}"


async def test_no_transcriber_when_an_agent_already_publishes_one(
    db, organisation, contact_centre, channel_connection
):
    interaction = await _voice_call(organisation, contact_centre, channel_connection)

    media = MagicMock(
        participants=AsyncMock(
            return_value=[
                Participant(identity="sip-caller", kind=ParticipantInfo.Kind.SIP),
                Participant(identity="kora-ai", kind=ParticipantInfo.Kind.AGENT),
            ]
        )
    )

    dispatch = AsyncMock()

    with patch("apps.agents.services.intervention.media_for", return_value=media):
        await _start_live_transcript(_plane_with(dispatch), interaction)

    dispatch.assert_not_awaited()


# --- Digital takeover ---------------------------------------------------------------


async def _whatsapp_with_agent(organisation, contact_centre, channel_connection):
    queue = await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
        channel=Interaction.Channel.WHATSAPP,
        queue=queue,
        status=Interaction.Status.IN_PROGRESS,
    )

    agent = await factories.AgentProfileFactory.create(organisation=organisation)
    await InteractionAssignment.objects.acreate(
        interaction=interaction,
        agent=agent,
        queue=queue,
        status=InteractionAssignment.Status.ACCEPTED,
        assigned_at=timezone.now(),
    )

    return interaction, agent


async def test_taking_over_whatsapp_moves_it_to_the_supervisor(
    db, organisation, contact_centre, channel_connection
):
    interaction, agent = await _whatsapp_with_agent(
        organisation, contact_centre, channel_connection
    )
    _user, membership, client = await _person(organisation, "supervisor")
    supervisor = await factories.AgentProfileFactory.create(
        organisation=organisation, membership=membership
    )
    frames = []

    async def capture(**kwargs):
        frames.append(kwargs)

    with patch("apps.agents.services.takeover.publish_workspace_frame", capture):
        response = await client.post(
            f"/api/v1/{organisation.id}/interactions/{interaction.id}/takeover"
        )

    assert response.status_code == 200, response.content

    owners = [
        (row.agent_id, row.status)
        async for row in InteractionAssignment.objects.filter(
            interaction=interaction
        ).order_by("created_at")
    ]

    assert owners == [
        (agent.id, InteractionAssignment.Status.ENDED),
        (supervisor.id, InteractionAssignment.Status.ACCEPTED),
    ]
    [frame] = frames
    assert frame["frame"] == "interaction.taken_over"
    assert frame["payload"] == {"interaction_id": str(interaction.id)}
    assert frame["agent_id"] == agent.id


async def test_takeover_is_for_supervisors_and_digital_conversations(
    db, organisation, contact_centre, channel_connection
):
    interaction, _agent = await _whatsapp_with_agent(
        organisation, contact_centre, channel_connection
    )
    _user, _membership, agent_client = await _person(organisation, "agent")
    refused = await agent_client.post(
        f"/api/v1/{organisation.id}/interactions/{interaction.id}/takeover"
    )
    assert refused.status_code == 403

    call = await _voice_call(organisation, contact_centre, channel_connection)
    _user, membership, client = await _person(organisation, "supervisor")
    await factories.AgentProfileFactory.create(
        organisation=organisation, membership=membership
    )
    voice = await client.post(
        f"/api/v1/{organisation.id}/interactions/{call.id}/takeover"
    )
    assert voice.status_code in (400, 422)
