"""Every action on a call goes to the LiveKit server that holds its room."""

from unittest.mock import AsyncMock, patch

import jwt
import pytest
from django.test import override_settings
from livekit.protocol.models import ParticipantInfo

from apps.agents.presence import PresenceStatus, set_presence
from apps.interactions.models import Interaction, InteractionAssignment
from apps.routing.bridge import ai_participant_identities
from apps.routing.services import request_human_handoff
from apps.routing.services.desk import accept_offer, listen_to_interaction
from apps.telephony.services.livekit.control import LiveKitControl
from apps.telephony.services.livekit.media_plane import media_plane
from apps.telephony.services.livekit.recording import start_session_recording
from apps.voice_agents.models import VoiceSession
from apps.voice_agents.services.sessions.hangup import hang_up_call
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

SELF_SECRET = "self-hosted-secret-of-32-chars-minimum"
CLOUD_SECRET = "cloud-project-secret-of-32-chars-minimum"

PLANES = dict(
    LIVEKIT_URL="ws://livekit:7880",
    LIVEKIT_PUBLIC_URL="ws://127.0.0.1:7880",
    LIVEKIT_API_KEY="selfkey",
    LIVEKIT_API_SECRET=SELF_SECRET,
    LIVEKIT_CLOUD_PROJECT_URL="wss://project.livekit.cloud",
    LIVEKIT_CLOUD_API_KEY="cloudkey",
    LIVEKIT_CLOUD_API_SECRET=CLOUD_SECRET,
    LIVEKIT_ROOM_TOKEN_TTL_SECONDS=3600,
    AWS_S3_ENDPOINT_URL="http://minio:9000",
    RECORDINGS_CLOUD_S3_ENDPOINT="",
)


@pytest.fixture(autouse=True)
def _planes():
    with override_settings(**PLANES):
        yield


@pytest.fixture
def queue(db, organisation, contact_centre):
    return factories.QueueFactory(
        organisation=organisation, contact_centre=contact_centre
    )


async def _session(organisation, interaction, plane="self_hosted", **extra):
    version = await factories.VoiceAgentVersionFactory.create(
        config={"greeting": "Hi", "recording_required": True}
    )
    return await factories.VoiceSessionFactory.create(
        organisation=organisation,
        interaction=interaction,
        voice_agent_version=version,
        room_name=f"room-{plane}-{interaction.id}",
        status=VoiceSession.Status.ACTIVE,
        media_plane=plane,
        **extra,
    )


async def _offer(organisation, queue, interaction):
    agent = await factories.AgentProfileFactory.create(organisation=organisation)
    await factories.AgentQueueMembershipFactory.create(
        organisation=organisation, agent=agent, queue=queue
    )

    await set_presence(
        organisation_id=organisation.id,
        agent_id=agent.id,
        status=PresenceStatus.AVAILABLE,
    )

    outcome = await request_human_handoff(interaction=interaction, queue_id=queue.id)

    return agent, outcome.assignment_id


def _claims(token, secret):
    return jwt.decode(
        token, secret, algorithms=["HS256"], options={"verify_aud": False}
    )


# --- only the assistant is removed -----------------------------------------

_KIND = ParticipantInfo.Kind


def test_only_agent_participants_are_selected_for_removal():
    room = [
        {"identity": "agent-AJ_1", "kind": _KIND.AGENT},
        {"identity": "sip_+234800", "kind": _KIND.SIP},
        {"identity": "whatsapp-caller", "kind": _KIND.CONNECTOR},
        {"identity": "designer-test", "kind": _KIND.STANDARD},
        {"identity": "supervisor-7", "kind": _KIND.STANDARD},
        {"identity": "EG_abc", "kind": _KIND.EGRESS},
        {"identity": "ingress-1", "kind": _KIND.INGRESS},
        # A person must never be removed because of how they are named.
        {"identity": "agent-smith", "kind": _KIND.STANDARD},
    ]
    assert ai_participant_identities(room) == ["agent-AJ_1"]


async def test_failed_removal_is_reported(organisation, queue, interaction):
    await _session(organisation, interaction)
    agent, assignment_id = await _offer(organisation, queue, interaction)

    with patch.object(
        LiveKitControl, "list_participants", side_effect=ConnectionError("down")
    ):
        result = await accept_offer(assignment_id=assignment_id, agent=agent)

    assert result["assistant_removed"] is False
    assert result["token"]


async def test_successful_removal_is_reported(organisation, queue, interaction):
    await _session(organisation, interaction)
    agent, assignment_id = await _offer(organisation, queue, interaction)

    with (
        patch.object(
            LiveKitControl,
            "list_participants",
            new_callable=AsyncMock,
            return_value=[{"identity": "agent-AJ_1", "kind": _KIND.AGENT}],
        ),
        patch.object(
            LiveKitControl, "remove_participant", new_callable=AsyncMock
        ) as remove,
    ):
        result = await accept_offer(assignment_id=assignment_id, agent=agent)

    assert result["assistant_removed"] is True
    assert result["removed_identities"] == ["agent-AJ_1"]
    remove.assert_awaited_once()


# --- the session's plane decides everything --------------------------------


async def test_cloud_call_is_accepted_on_the_cloud_project(
    organisation, queue, interaction
):
    session = await _session(organisation, interaction, plane="cloud")
    agent, assignment_id = await _offer(organisation, queue, interaction)
    used: list[str] = []

    async def _list(self, room_name):
        used.append(self.url)
        return []

    with patch.object(LiveKitControl, "list_participants", _list):
        result = await accept_offer(assignment_id=assignment_id, agent=agent)

    assert result["media_url"] == "wss://project.livekit.cloud"
    claims = _claims(result["token"], CLOUD_SECRET)
    assert claims["iss"] == "cloudkey"
    assert claims["video"]["room"] == session.room_name
    assert claims["exp"] - claims["nbf"] == 3600
    assert used == ["wss://project.livekit.cloud"]


async def test_listening_to_a_cloud_call_uses_the_cloud_project(
    organisation, interaction
):
    user = await factories.UserFactory.create()
    await _session(organisation, interaction, plane="cloud")

    result = await listen_to_interaction(
        organisation_id=organisation.id,
        user_id=user.id,
        interaction_id=interaction.id,
    )

    assert result["media_url"] == "wss://project.livekit.cloud"
    claims = _claims(result["token"], CLOUD_SECRET)
    assert claims["video"]["canPublish"] is False
    assert claims["video"]["hidden"] is True


async def test_self_hosted_call_stays_self_hosted(organisation, queue, interaction):
    await _session(organisation, interaction)
    agent, assignment_id = await _offer(organisation, queue, interaction)

    with patch.object(
        LiveKitControl, "list_participants", new_callable=AsyncMock, return_value=[]
    ):
        result = await accept_offer(assignment_id=assignment_id, agent=agent)

    assert result["media_url"] == "ws://127.0.0.1:7880"
    assert _claims(result["token"], SELF_SECRET)["iss"] == "selfkey"


async def test_missing_credentials_leave_the_offer_open(
    organisation, queue, interaction
):
    from apps.common.exceptions import ServiceUnavailableError

    await _session(organisation, interaction, plane="cloud")
    agent, assignment_id = await _offer(organisation, queue, interaction)

    with override_settings(LIVEKIT_CLOUD_API_SECRET=""):
        with pytest.raises(ServiceUnavailableError):
            await accept_offer(assignment_id=assignment_id, agent=agent)

    offer = await InteractionAssignment.objects.aget(pk=assignment_id)
    assert offer.status == InteractionAssignment.Status.OFFERED


def test_there_is_no_development_key_fallback():
    with override_settings(LIVEKIT_API_KEY="", LIVEKIT_API_SECRET=""):
        assert media_plane("self_hosted").has_token_credentials is False


# --- recording --------------------------------------------------------------


async def test_cloud_recording_needs_storage_the_cloud_can_reach(
    organisation, interaction
):
    session = await _session(organisation, interaction, plane="cloud")

    with patch.object(
        LiveKitControl, "start_audio_egress", new_callable=AsyncMock
    ) as start:
        result = await start_session_recording(session)

    start.assert_not_awaited()
    assert result["started"] is False
    assert "RECORDINGS_CLOUD_S3_ENDPOINT" in result["error"]


@pytest.mark.parametrize(
    ("plane", "server", "storage"),
    [
        ("self_hosted", "ws://livekit:7880", "http://minio:9000"),
        ("cloud", "wss://project.livekit.cloud", "https://s3.example.com"),
    ],
)
async def test_recording_goes_to_the_session_plane(
    organisation, interaction, plane, server, storage
):
    session = await _session(organisation, interaction, plane=plane)
    calls: list = []

    async def _start(self, *, room_name, interaction_id, s3_endpoint):
        calls.append((self.url, room_name, s3_endpoint))
        return "EG_1"

    with (
        override_settings(RECORDINGS_CLOUD_S3_ENDPOINT="https://s3.example.com"),
        patch.object(LiveKitControl, "start_audio_egress", _start),
    ):
        first = await start_session_recording(session)
        second = await start_session_recording(session)

    assert calls == [(server, session.room_name, storage)]
    assert first == {"egress_id": "EG_1", "started": True}
    assert second == {"egress_id": "EG_1", "started": False}


# --- hanging up -------------------------------------------------------------


@pytest.mark.parametrize("plane", ["self_hosted", "cloud"])
async def test_hang_up_deletes_the_room_on_its_own_plane(
    organisation, interaction, plane
):
    session = await _session(organisation, interaction, plane=plane)
    deleted: list = []

    async def _delete(self, room_name):
        deleted.append((self.api_key, room_name))

    with patch.object(LiveKitControl, "delete_room", _delete):
        result = await hang_up_call(session)

    key = "selfkey" if plane == "self_hosted" else "cloudkey"
    assert deleted == [(key, session.room_name)]
    assert result == {"hung_up": True}


async def test_whatsapp_hang_up_disconnects_metas_leg_first(
    organisation, contact_centre
):
    connection = await factories.ChannelConnectionFactory.create(
        organisation=organisation, contact_centre=contact_centre
    )
    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=connection,
        channel=Interaction.Channel.WHATSAPP,
        provider_call_id="wacall-1",
    )

    session = await _session(organisation, interaction, plane="cloud")
    order: list = []

    async def _disconnect(self, **kwargs):
        order.append(("disconnect", kwargs))

    async def _delete(self, room_name):
        order.append(("delete", room_name))

    with (
        patch(
            "apps.voice_agents.services.sessions.hangup.whatsapp_access_token",
            new_callable=AsyncMock,
            return_value="meta-token",
        ),
        patch.object(LiveKitControl, "disconnect_whatsapp_call", _disconnect),
        patch.object(LiveKitControl, "delete_room", _delete),
    ):
        await hang_up_call(session)

    assert order == [
        (
            "disconnect",
            {
                "whatsapp_call_id": "wacall-1",
                "whatsapp_api_key": "meta-token",
                "user_initiated": False,
            },
        ),
        ("delete", session.room_name),
    ]


async def test_hang_up_failure_is_not_reported_as_success(organisation, interaction):
    session = await _session(organisation, interaction)

    with patch.object(
        LiveKitControl, "delete_room", side_effect=ConnectionError("down")
    ):
        result = await hang_up_call(session)

    assert result["hung_up"] is False
    assert result["error"]


@pytest.mark.parametrize("removal_works", [True, False])
async def test_the_desk_is_told_whether_the_assistant_left(
    organisation, queue, interaction, removal_works
):
    from testkit.client import AuthenticatedTestAsyncClient
    from testkit.tokens import aissue_hs256_token

    await _session(organisation, interaction)
    agent, assignment_id = await _offer(organisation, queue, interaction)
    user_id = await _user_id(agent)
    secret = "desk-accept-secret-of-32-bytes-min"
    with override_settings(
        AUTH_JWT_SECRET=secret, AUTH_TOKEN_SECRET=secret, AUTH_JWT_ALGORITHM="HS256"
    ):
        token = await aissue_hs256_token(
            subject=str(user_id),
            organisation_id=str(organisation.id),
            secret=secret,
        )

        listing = patch.object(
            LiveKitControl,
            "list_participants",
            new_callable=AsyncMock,
            return_value=[],
            side_effect=None if removal_works else ConnectionError("down"),
        )
        with listing:
            response = await AuthenticatedTestAsyncClient(token=token).post(
                f"/api/v1/{organisation.id}/workspace/offers/{assignment_id}/accept"
            )

    assert response.status_code == 200, response.content
    assert response.json()["assistant_removed"] is removal_works


async def _user_id(agent):
    from apps.workforce.models import AgentProfile

    row = await AgentProfile.objects.select_related("membership").aget(pk=agent.pk)
    return row.membership.user_id
