"""S26: Whisper, Barge and Take over, enforced by the LiveKit server API (mocked)."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.test import override_settings
from django.utils import timezone
from livekit.protocol.models import ParticipantInfo

from apps.agents.models import SupervisorIntervention
from apps.agents.services.intervention import close_orphaned_interventions
from apps.agents.services.intervention_media import Participant, apply_mode
from apps.audit.models import AuditEvent
from apps.interactions.models import Interaction, InteractionAssignment
from apps.notifications.models import NotificationInboxItem
from apps.voice_agents.models import VoiceSession
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

SECRET = "s26-intervention-test-secret-32-bytes"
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


class FakeMedia:
    """Records each LiveKit server call; the room has caller, agent and supervisor."""

    def __init__(self, participants):
        self.rows = participants
        self.calls: list[tuple] = []

    async def participants(self, room):
        return list(self.rows)

    async def set_speaking(self, room, identity, *, mode):
        self.calls.append(("speaking", identity, mode))

    async def set_subscribed(self, room, identity, track_sids, subscribe):
        self.calls.append(("subscribe", identity, tuple(track_sids), subscribe))

    async def remove(self, room, identity):
        self.calls.append(("remove", identity))
        self.rows = [p for p in self.rows if p.identity != identity]


@pytest.fixture(autouse=True)
def _settings():
    with override_settings(**SETTINGS):
        yield


async def _call(organisation, contact_centre, channel_connection):
    queue = await factories.QueueFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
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

    version = await factories.VoiceAgentVersionFactory.create()
    await factories.VoiceSessionFactory.create(
        organisation=organisation,
        interaction=interaction,
        voice_agent_version=version,
        room_name=f"call-{interaction.id}",
        status=VoiceSession.Status.ACTIVE,
        media_plane="self_hosted",
    )

    return interaction, agent


async def _client(organisation, role="supervisor"):
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )

    return user, AuthenticatedTestAsyncClient(token=token)


def _room(agent, user):
    return [
        Participant(identity="sip-caller", kind=ParticipantInfo.Kind.SIP),
        Participant(identity=f"softphone-{agent.id}"),
        Participant(identity=f"supervisor-{user.id}", audio_track_sids=["TR_sup"]),
    ]


async def test_whisper_then_barge_then_stop(
    db, organisation, contact_centre, channel_connection
):
    interaction, agent = await _call(organisation, contact_centre, channel_connection)
    user, client = await _client(organisation)
    media = FakeMedia(_room(agent, user))
    frames = []

    async def capture(**kwargs):
        frames.append(kwargs)

    with (
        patch("apps.agents.services.intervention.media_for", return_value=media),
        patch("apps.agents.services.intervention.publish_workspace_frame", capture),
    ):
        base = f"/api/v1/{organisation.id}"
        started = await client.post(
            f"{base}/interactions/{interaction.id}/interventions",
            json={"mode": "whisper"},
        )
        assert started.status_code == 200, started.content
        body = started.json()
        assert body["mode"] == "whisper" and body["token"] and body["can_publish"]
        # Whisper: only the desk agent subscribes to the supervisor's track.
        assert ("speaking", f"supervisor-{user.id}", "whisper") in media.calls
        assert ("subscribe", "sip-caller", ("TR_sup",), False) in media.calls
        assert ("subscribe", f"softphone-{agent.id}", ("TR_sup",), True) in media.calls
        assert body["enforced"]["audience"] == [f"softphone-{agent.id}"]

        media.calls.clear()
        changed = await client.patch(
            f"{base}/interventions/{body['id']}", json={"mode": "barge"}
        )
        assert changed.status_code == 200, changed.content
        assert ("subscribe", "sip-caller", ("TR_sup",), True) in media.calls

        stopped = await client.delete(f"{base}/interventions/{body['id']}")
        assert stopped.status_code == 200
        assert stopped.json()["ended_reason"] == "stopped"

    row = await SupervisorIntervention.objects.aget(pk=body["id"])
    assert [h["mode"] for h in row.mode_history] == ["whisper", "barge"]

    actions = [
        a
        async for a in AuditEvent.objects.filter(resource_id=str(interaction.id))
        .order_by("occurred_at")
        .values_list("action", flat=True)
    ]

    assert actions == [
        "intervention.started",
        "intervention.changed",
        "intervention.ended",
    ]

    agent_frames = [f["frame"] for f in frames if f.get("agent_id") == str(agent.id)]
    assert agent_frames == [
        "intervention.started",
        "intervention.changed",
        "intervention.ended",
    ]


async def test_monitor_is_silent_to_the_agent_by_default(
    db, organisation, contact_centre, channel_connection
):
    interaction, agent = await _call(organisation, contact_centre, channel_connection)
    user, client = await _client(organisation)
    media = FakeMedia(_room(agent, user))
    frames = []

    async def capture(**kwargs):
        frames.append(kwargs)

    with (
        patch("apps.agents.services.intervention.media_for", return_value=media),
        patch("apps.agents.services.intervention.publish_workspace_frame", capture),
    ):
        response = await client.post(
            f"/api/v1/{organisation.id}/interactions/{interaction.id}/interventions",
            json={"mode": "monitor"},
        )

    assert response.status_code == 200, response.content
    assert response.json()["can_publish"] is False
    assert ("speaking", f"supervisor-{user.id}", "monitor") in media.calls
    assert not [f for f in frames if f.get("agent_id")]
    audit = await AuditEvent.objects.aget(action="intervention.started")
    assert audit.metadata["agent_notified"] is False


async def test_takeover_removes_the_agent(
    db, organisation, contact_centre, channel_connection
):
    interaction, agent = await _call(organisation, contact_centre, channel_connection)
    user, client = await _client(organisation)
    media = FakeMedia(_room(agent, user))
    with (
        patch("apps.agents.services.intervention.media_for", return_value=media),
        patch("apps.agents.services.intervention.publish_workspace_frame"),
    ):
        response = await client.post(
            f"/api/v1/{organisation.id}/interactions/{interaction.id}/interventions",
            json={"mode": "takeover"},
        )

    assert response.status_code == 200, response.content
    assert ("remove", f"softphone-{agent.id}") in media.calls
    assert ("subscribe", "sip-caller", ("TR_sup",), True) in media.calls


async def test_agents_and_qa_takeover_are_refused(
    db, organisation, contact_centre, channel_connection
):
    interaction, _agent = await _call(organisation, contact_centre, channel_connection)
    _, agent_client = await _client(organisation, role="agent")
    _, qa_client = await _client(organisation, role="qa")
    url = f"/api/v1/{organisation.id}/interactions/{interaction.id}/interventions"

    with patch("apps.agents.services.intervention.media_for"):
        assert (
            await agent_client.post(url, json={"mode": "monitor"})
        ).status_code == 403
        assert (await qa_client.post(url, json={"mode": "takeover"})).status_code == 403


async def test_whisper_needs_a_person_on_the_call(
    db, organisation, contact_centre, channel_connection
):
    interaction, _agent = await _call(organisation, contact_centre, channel_connection)
    await InteractionAssignment.objects.filter(interaction=interaction).aupdate(
        status=InteractionAssignment.Status.ENDED
    )
    _, client = await _client(organisation)

    with patch("apps.agents.services.intervention.media_for"):
        response = await client.post(
            f"/api/v1/{organisation.id}/interactions/{interaction.id}/interventions",
            json={"mode": "whisper"},
        )

    assert response.status_code == 400


async def test_orphan_is_closed_after_the_call_ends_and_raises_an_alert(
    db, organisation, contact_centre, channel_connection
):
    interaction, agent = await _call(organisation, contact_centre, channel_connection)
    user, _ = await _client(organisation)
    row = await SupervisorIntervention.objects.acreate(
        organisation=organisation,
        interaction=interaction,
        supervisor=user,
        mode="barge",
        mode_history=[
            {"mode": "barge", "at": (timezone.now() - timedelta(minutes=2)).isoformat()}
        ],
        room_name=f"call-{interaction.id}",
        identity=f"supervisor-{user.id}",
    )

    with patch("apps.agents.services.intervention.publish_workspace_frame"):
        assert await close_orphaned_interventions() == 0
        await Interaction.objects.filter(pk=interaction.pk).aupdate(
            status=Interaction.Status.COMPLETED, ended_at=timezone.now()
        )
        assert await close_orphaned_interventions() == 1

    await row.arefresh_from_db()
    assert row.ended_reason == "orphaned" and row.ended_at
    audit = await AuditEvent.objects.aget(action="intervention.orphan_closed")
    assert audit.metadata["durations"]["barge"] >= 100
    assert await NotificationInboxItem.objects.filter(user=user).aexists()


async def test_apply_mode_before_the_supervisor_joins_only_uses_token_grants():
    media = FakeMedia([Participant(identity="sip-caller")])
    result = await apply_mode(media, room="r", identity="supervisor-x", mode="whisper")
    assert result["joined"] is False
    assert media.calls == []


async def test_a_call_without_a_room_is_refused_and_leaves_no_row(
    db, organisation, contact_centre, channel_connection
):
    interaction, _agent = await _call(organisation, contact_centre, channel_connection)
    await VoiceSession.objects.filter(interaction=interaction).aupdate(room_name="")
    _, client = await _client(organisation)

    with patch("apps.agents.services.intervention.media_for"):
        response = await client.post(
            f"/api/v1/{organisation.id}/interactions/{interaction.id}/interventions",
            json={"mode": "monitor"},
        )

    assert response.status_code == 400
    assert "no live audio" in response.json()["detail"]
    assert not await SupervisorIntervention.objects.filter(
        interaction=interaction
    ).aexists()


async def test_media_server_down_is_a_503_and_leaves_no_row(
    db, organisation, contact_centre, channel_connection
):
    interaction, _agent = await _call(organisation, contact_centre, channel_connection)
    _, client = await _client(organisation)

    class Down(FakeMedia):
        async def participants(self, room):
            raise ConnectionError("livekit down")

    with patch("apps.agents.services.intervention.media_for", return_value=Down([])):
        response = await client.post(
            f"/api/v1/{organisation.id}/interactions/{interaction.id}/interventions",
            json={"mode": "barge"},
        )

    assert response.status_code == 503
    assert not await SupervisorIntervention.objects.filter(
        interaction=interaction
    ).aexists()
