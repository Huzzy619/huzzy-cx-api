"""M07: a desk agent's voice call on a phone (research/mobile/sprints/M07).

The phone's leg is remembered on accept, so a crash or kill can rejoin within
the grace; after it the call is re-queued. Hold plays hold music through the
voice worker and records timeline events; End hangs up without a grace.
"""

import json
from unittest import mock
from unittest.mock import AsyncMock

import pytest
from django.test import override_settings

from apps.agents.presence import PresenceStatus, set_presence
from apps.audit.models import AuditEvent
from apps.identity.models import OrganisationMembership
from apps.interactions.models import InteractionAssignment, InteractionEvent
from apps.routing import calls
from apps.routing.services import request_human_handoff
from apps.telephony.views.webhooks import _observe_desk_agent
from apps.voice_agents.models import VoiceSession
from apps.workforce.models import AgentProfile
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

SECRET = "m07-calls-secret-32-bytes-long-ok"
SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    PUSH_PROVIDER="console",
    LIVEKIT_URL="",
    LIVEKIT_API_KEY="devkey",
    LIVEKIT_API_SECRET="secret_dev_key_koracx_32chars_min",
    CALL_REJOIN_GRACE_SECONDS=30,
)
PASSWORD = "secret-pass"
PHONE = "7b2e3d4c-5f6a-4b7c-9d8e-0f1a2b3c4d5e"


@pytest.fixture(autouse=True)
def _env():
    with (
        override_settings(**SETTINGS),
        mock.patch(
            "apps.routing.services.desk.mint_room_token", return_value="room-token"
        ),
        mock.patch(
            "apps.routing.services.desk.drop_ai_from_live_room",
            new_callable=AsyncMock,
            return_value=[],
        ),
        mock.patch(
            "apps.voice_agents.services.sessions.events._after_hangup",
            new_callable=AsyncMock,
        ),
    ):
        yield


@pytest.fixture
def queue(db, organisation, contact_centre):
    return factories.QueueFactory(
        organisation=organisation, contact_centre=contact_centre, name="Tier 2"
    )


def _mobile():
    return {
        "X-Kora-Client": "mobile/1.2.0 (ios)",
        "X-Kora-Device-Id": PHONE,
        "X-Kora-Device-Name": "iPhone 16",
    }


async def _agent(organisation, queue):
    user = await factories.UserFactory.create(password=PASSWORD)
    membership = await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=OrganisationMembership.Role.AGENT
    )
    agent = await factories.AgentProfileFactory.create(
        organisation=organisation, membership=membership
    )
    await factories.AgentQueueMembershipFactory.create(
        organisation=organisation, agent=agent, queue=queue
    )

    await set_presence(
        organisation_id=organisation.id,
        agent_id=agent.id,
        status=PresenceStatus.AVAILABLE,
    )

    return user, agent


async def _client(user, *, mobile: bool) -> AuthenticatedTestAsyncClient:
    response = await AuthenticatedTestAsyncClient().post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
        headers=_mobile() if mobile else {},
    )

    assert response.status_code == 200, response.content
    return AuthenticatedTestAsyncClient(token=response.json()["access_token"])


async def _accepted_call(organisation, queue, interaction, *, mobile=True):
    session = await factories.VoiceSessionFactory.create(
        organisation=organisation,
        interaction=interaction,
        room_name=f"call-{interaction.id}",
        status=VoiceSession.Status.ACTIVE,
    )

    user, agent = await _agent(organisation, queue)
    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)
    client = await _client(user, mobile=mobile)
    accepted = await client.post(
        f"/api/v1/{organisation.id}/workspace/offers/{outcome.assignment_id}/accept",
        headers={**(_mobile() if mobile else {}), "Idempotency-Key": "k-accept"},
    )
    assert accepted.status_code == 200, accepted.content

    return client, agent, session, accepted.json()


def _webhook(event: str, room: str, identity: str, reason: str = "") -> bytes:
    participant = {"identity": identity, "kind": "STANDARD"}

    if reason:
        participant["disconnectReason"] = reason

    return json.dumps(
        {"event": event, "room": {"name": room}, "participant": participant}
    ).encode()


async def test_mobile_app_is_a_delivery_channel(db):
    assert AgentProfile.DeliveryChannel.MOBILE_APP == "mobile_app"


async def test_a_phone_accept_is_offered_for_rejoin_after_a_crash(
    db, organisation, queue, interaction
):
    client, agent, session, body = await _accepted_call(
        organisation, queue, interaction
    )
    assert body["token"] == "room-token"

    response = await client.get(
        f"/api/v1/{organisation.id}/workspace/calls/active", headers=_mobile()
    )

    assert response.status_code == 200, response.content
    [call] = response.json()
    assert call["interaction_id"] == str(interaction.id)
    assert call["room_name"] == session.room_name
    assert call["on_hold"] is False and call["queue_name"] == "Tier 2"


async def test_a_voice_offer_says_it_is_a_call(db, organisation, queue, interaction):
    user, _agent_profile = await _agent(organisation, queue)
    await request_human_handoff(interaction=interaction, queue_id=queue.id)
    client = await _client(user, mobile=True)

    response = await client.get(f"/api/v1/{organisation.id}/workspace/offers")

    assert response.status_code == 200, response.content
    assert [o["channel"] for o in response.json()["items"]] == [interaction.channel]


async def test_a_web_accept_is_not_tracked(db, organisation, queue, interaction):
    client, agent, session, _ = await _accepted_call(
        organisation, queue, interaction, mobile=False
    )

    assert await calls.get_leg(session.room_name, agent.id) is None
    response = await client.get(f"/api/v1/{organisation.id}/workspace/calls/active")
    assert response.json() == []


async def test_a_dropped_phone_is_requeued_after_the_grace(
    db, organisation, queue, interaction
):
    _client_, agent, session, _ = await _accepted_call(organisation, queue, interaction)
    identity = f"softphone-{agent.id}"

    with mock.patch(
        "workers.interaction_tasks.requeue_dropped_call.apply_async"
    ) as later:
        await _observe_desk_agent(
            _webhook("participant_left", session.room_name, identity, "SIGNAL_CLOSE")
        )

    [call] = later.call_args_list
    room, agent_id, left_at = call.kwargs["args"]
    assert call.kwargs["countdown"] == 30

    assert await calls.requeue_if_not_back(room, agent_id, left_at) == "requeued"

    assignment = await InteractionAssignment.objects.aget(
        interaction=interaction, agent=agent
    )
    assert assignment.ended_at is not None
    assert assignment.reason == "agent_disconnected"
    assert await InteractionEvent.objects.filter(
        interaction=interaction, event_type="agent.disconnected"
    ).aexists()


async def test_rejoining_inside_the_grace_keeps_the_call(
    db, organisation, queue, interaction
):
    client, agent, session, _ = await _accepted_call(organisation, queue, interaction)
    identity = f"softphone-{agent.id}"

    with mock.patch(
        "workers.interaction_tasks.requeue_dropped_call.apply_async"
    ) as later:
        await _observe_desk_agent(
            _webhook("participant_left", session.room_name, identity, "SIGNAL_CLOSE")
        )

    left_at = later.call_args.kwargs["args"][2]

    with mock.patch(
        "apps.routing.services.call_controls.mint_room_token",
        return_value="fresh-token",
    ):
        rejoined = await client.post(
            f"/api/v1/{organisation.id}/workspace/calls/{interaction.id}/rejoin",
            headers=_mobile(),
        )

    assert rejoined.status_code == 200, rejoined.content
    assert rejoined.json()["token"] == "fresh-token"
    await _observe_desk_agent(
        _webhook("participant_joined", session.room_name, identity)
    )

    assert (
        await calls.requeue_if_not_back(session.room_name, str(agent.id), left_at)
        == "rejoined"
    )
    assignment = await InteractionAssignment.objects.aget(
        interaction=interaction, agent=agent
    )
    assert assignment.ended_at is None


@pytest.mark.parametrize("reason", ["CLIENT_INITIATED", "DUPLICATE_IDENTITY"])
async def test_leaving_on_purpose_or_being_replaced_starts_no_grace(
    db, organisation, queue, interaction, reason
):
    _c, agent, session, _ = await _accepted_call(organisation, queue, interaction)

    with mock.patch(
        "workers.interaction_tasks.requeue_dropped_call.apply_async"
    ) as later:
        await _observe_desk_agent(
            _webhook(
                "participant_left", session.room_name, f"softphone-{agent.id}", reason
            )
        )

    later.assert_not_called()


async def test_end_hangs_up_and_skips_the_grace(db, organisation, queue, interaction):
    client, agent, session, _ = await _accepted_call(organisation, queue, interaction)

    with mock.patch(
        "apps.voice_agents.services.sessions.hangup.hang_up_call",
        new_callable=AsyncMock,
        return_value={"hung_up": True},
    ) as hang_up:
        ended = await client.post(
            f"/api/v1/{organisation.id}/workspace/calls/{interaction.id}/end",
            headers=_mobile(),
        )

    assert ended.status_code == 200, ended.content
    hang_up.assert_awaited_once()

    with mock.patch(
        "workers.interaction_tasks.requeue_dropped_call.apply_async"
    ) as later:
        await _observe_desk_agent(
            _webhook(
                "participant_left",
                session.room_name,
                f"softphone-{agent.id}",
                "SIGNAL_CLOSE",
            )
        )

    later.assert_not_called()


async def test_hold_plays_music_and_resume_removes_it(
    db, organisation, queue, interaction
):
    client, agent, session, _ = await _accepted_call(organisation, queue, interaction)
    control = mock.MagicMock(create_agent_dispatch=AsyncMock())
    base = f"/api/v1/{organisation.id}/interactions/{interaction.id}"

    with mock.patch(
        "apps.routing.services.call_controls.media_plane",
        return_value=mock.MagicMock(control=lambda: control),
    ):
        held = await client.post(f"{base}/hold", headers=_mobile())
        again = await client.post(f"{base}/hold", headers=_mobile())

    assert held.status_code == 200, held.content

    assert held.json() == {
        "interaction_id": str(interaction.id),
        "status": "on_hold",
        "hold_audio": True,
    }

    assert again.json()["status"] == "on_hold"
    control.create_agent_dispatch.assert_awaited_once()
    assert control.create_agent_dispatch.call_args.kwargs["metadata"]["mode"] == "hold"

    [active] = (
        await client.get(
            f"/api/v1/{organisation.id}/workspace/calls/active", headers=_mobile()
        )
    ).json()

    assert active["on_hold"] is True

    with mock.patch(
        "apps.routing.services.call_controls.drop_ai_from_live_room",
        new_callable=AsyncMock,
        return_value=["agent-hold"],
    ) as drop:
        resumed = await client.post(f"{base}/resume", headers=_mobile())

    assert resumed.json()["status"] == "active"
    drop.assert_awaited_once()

    kinds = [
        e.event_type
        async for e in InteractionEvent.objects.filter(
            interaction=interaction, source_scope="call_controls"
        ).order_by("received_at")
    ]

    assert kinds == ["call.hold_started", "call.hold_ended"]

    actions = [
        a.action
        async for a in AuditEvent.objects.filter(
            resource_id=str(interaction.id)
        ).order_by("occurred_at")
    ]

    assert actions == ["interaction.hold", "interaction.resume"]
    await interaction.arefresh_from_db()
    assert interaction.status == "in_progress"


async def test_someone_else_cannot_hold_or_rejoin(db, organisation, queue, interaction):
    await _accepted_call(organisation, queue, interaction)
    other_user, _other = await _agent(organisation, queue)
    other = await _client(other_user, mobile=True)

    held = await other.post(
        f"/api/v1/{organisation.id}/interactions/{interaction.id}/hold",
        headers=_mobile(),
    )
    rejoined = await other.post(
        f"/api/v1/{organisation.id}/workspace/calls/{interaction.id}/rejoin",
        headers=_mobile(),
    )

    assert held.status_code == 404
    assert rejoined.status_code == 404
