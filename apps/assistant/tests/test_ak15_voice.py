"""Voice mode and dictation sessions (AK14, AK15).

The API hands out a room, a token for one microphone, and dispatches the
assistant worker with nothing but a mode, a language and a voice.
"""

import json

import pytest
from django.test import override_settings
from jwt import decode

from apps.assistant.models import AssistantSettings
from apps.identity.models import OrganisationMembership
from apps.telephony.services.livekit.media_plane import MediaPlane
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

Role = OrganisationMembership.Role


class FakeControl:
    def __init__(self):
        self.dispatched = []
        self.deleted = []

    async def create_agent_dispatch(self, *, room_name, agent_name, metadata):
        self.dispatched.append((room_name, agent_name, metadata))

    async def delete_room(self, room_name):
        self.deleted.append(room_name)


@pytest.fixture
def control(monkeypatch):
    fake = FakeControl()

    plane = MediaPlane(
        name="self_hosted",
        url="ws://livekit:7880",
        public_url="ws://127.0.0.1:7880",
        api_key="devkey",
        api_secret="secret_dev_key_koracx_32chars_min",
        recording_endpoint="",
    )

    monkeypatch.setattr(MediaPlane, "control", lambda self: fake)
    monkeypatch.setattr(
        "apps.assistant.services.voice.sessions.media_plane", lambda name: plane
    )

    return fake


async def _client(member) -> AuthenticatedTestAsyncClient:
    token = await aissue_hs256_token(
        subject=str(member.user_id),
        organisation_id=str(member.organisation_id),
        membership_id=str(member.id),
        role=member.role,
    )
    return AuthenticatedTestAsyncClient(token=token)


def _url(member, path="/sessions") -> str:
    return f"/api/v1/{member.organisation_id}/assistant/voice{path}"


async def _start(member, **body):
    return await (await _client(member)).post(
        _url(member), json={"mode": "assistant", **body}
    )


async def test_a_session_is_one_room_one_microphone_and_the_worker(control):
    member = await factories.MembershipFactory.create(role=Role.SUPERVISOR)

    response = await _start(member, language="en")

    assert response.status_code == 201
    body = response.json()
    assert body["room"].startswith("assistant-")
    assert body["url"] == "ws://127.0.0.1:7880"
    claims = decode(body["token"], options={"verify_signature": False})
    assert claims["video"]["room"] == body["room"]
    assert claims["video"]["canPublishSources"] == ["microphone"]
    assert claims["sub"] == f"kora-user-{member.user_id}"
    room, agent, metadata = control.dispatched[0]
    assert (room, agent) == (body["room"], "kora-assistant")

    assert json.loads(json.dumps(metadata)) == {
        "mode": "assistant",
        "language": "en",
        "voice": "9626c31c-bec5-4cca-baa8-f8ba9e84c8bc",
    }


async def test_dictation_asks_the_worker_for_transcription_only(control):
    member = await factories.MembershipFactory.create(role=Role.AGENT)

    response = await _start(member, mode="dictation")

    assert response.status_code == 201
    assert control.dispatched[0][2] == {"mode": "dictation"}


async def test_a_new_session_ends_the_users_old_one(control):
    member = await factories.MembershipFactory.create(role=Role.OWNER)

    first = (await _start(member)).json()["room"]
    second = (await _start(member)).json()["room"]

    assert control.deleted == [first]
    assert second != first


@override_settings(ASSISTANT_VOICE_ENABLED=False)
async def test_voice_is_off_until_it_is_turned_on(control):
    member = await factories.MembershipFactory.create(role=Role.OWNER)

    assert (await _start(member)).status_code == 404
    assert not control.dispatched


async def test_an_organisation_can_switch_voice_off(control):
    member = await factories.MembershipFactory.create(role=Role.ADMIN)
    await AssistantSettings.objects.acreate(
        organisation_id=member.organisation_id, voice_enabled=False
    )

    assert (await _start(member)).status_code == 404


async def test_a_session_needs_a_signed_in_user(control):
    member = await factories.MembershipFactory.create(role=Role.OWNER)

    response = await AuthenticatedTestAsyncClient(token="").post(
        _url(member), json={"mode": "assistant"}
    )

    assert response.status_code in (401, 403)
    assert not control.dispatched


async def test_only_owners_and_admins_change_the_voice_settings(control):
    owner = await factories.MembershipFactory.create(role=Role.OWNER)
    org = await owner.organisation.__class__.objects.aget(id=owner.organisation_id)
    agent = await factories.MembershipFactory.create(organisation=org, role=Role.AGENT)
    url = f"/api/v1/{owner.organisation_id}/assistant/settings"

    denied = await (await _client(agent)).patch(url, json={"force_own_speech": True})
    saved = await (await _client(owner)).patch(url, json={"force_own_speech": True})

    assert denied.status_code == 403
    assert saved.json()["force_own_speech"] is True
    assert saved.json()["voice_enabled"] is True


def test_voice_rooms_are_not_calls_to_the_telephony_webhooks():
    from apps.telephony.providers.livekit import LiveKitTelephonyAdapter

    body = json.dumps(
        {"event": "room_finished", "room": {"name": "assistant-1", "sid": "RM_1"}}
    ).encode()

    assert (
        LiveKitTelephonyAdapter(api_key="k", api_secret="s").parse_webhook(
            headers={}, body=body
        )
        == []
    )
