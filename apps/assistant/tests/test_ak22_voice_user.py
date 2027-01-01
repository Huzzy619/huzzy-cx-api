"""Voice onboarding, voices, captions and the spoken greeting (AK22)."""

import uuid

import pytest

from apps.assistant.models import AssistantMessage, AssistantUserSettings
from apps.assistant.repositories.assistant import assistant_thread_repository
from apps.assistant.services.voice.preferences import (
    CONTINUE_GREETING,
    NEW_THREAD_GREETING,
    VoiceGreetingService,
)
from apps.assistant.voices import catalogue
from apps.assistant.voices.catalogue import INTROS, VOICES
from apps.assistant.voices.storage import ClipError
from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

from .test_ak15_voice import FakeControl, control  # noqa: F401  (fixture)

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

Role = OrganisationMembership.Role


@pytest.fixture
def clips(monkeypatch):
    """A store that holds whatever the manifest points at, so no test needs S3."""

    stored = {
        key: b"audio:" + key.encode() * 200
        for group in catalogue._manifest().values()
        for key in group.values()
    }

    def get(key):
        if key not in stored:
            raise ClipError(key)
        return stored[key]

    monkeypatch.setattr("apps.assistant.services.voice.preferences.get_clip", get)

    return stored


def test_every_voice_and_intro_line_has_a_stored_clip_in_the_manifest():
    for voice in VOICES:
        assert catalogue.sample_key(voice.slug), voice.slug
    for name in INTROS:
        assert catalogue.intro_key(name), name


async def test_a_store_that_cannot_be_reached_reads_as_a_missing_clip(monkeypatch):
    member = await factories.MembershipFactory.create(role=Role.AGENT)

    def down(_key):
        raise ClipError("store down")

    monkeypatch.setattr("apps.assistant.services.voice.preferences.get_clip", down)
    client = await _client(member)

    assert (await client.get(_url(member, "/voices/arlo/sample"))).status_code == 404
    assert (await client.get(_url(member, "/intro/welcome"))).status_code == 404


async def _client(member):
    token = await aissue_hs256_token(
        subject=str(member.user_id),
        organisation_id=str(member.organisation_id),
        membership_id=str(member.id),
        role=member.role,
    )
    return AuthenticatedTestAsyncClient(token=token)


def _url(member, path) -> str:
    return f"/api/v1/{member.organisation_id}/assistant/voice{path}"


async def test_the_voice_list_names_no_provider_and_every_voice_has_a_sample(clips):
    member = await factories.MembershipFactory.create(role=Role.AGENT)
    client = await _client(member)

    listed = (await client.get(_url(member, "/voices"))).json()

    assert [v["id"] for v in listed] == [v.slug for v in VOICES]
    assert all(set(v) == {"id", "name", "character"} for v in listed)

    for voice in listed:
        clip = await client.get(_url(member, f"/voices/{voice['id']}/sample"))
        assert clip.status_code == 200
        assert clip["Content-Type"] == "audio/mpeg"
        assert len(clip.content) > 1000


async def test_an_unknown_voice_has_no_sample():
    member = await factories.MembershipFactory.create(role=Role.AGENT)

    response = await (await _client(member)).get(_url(member, "/voices/nobody/sample"))
    assert response.status_code == 404


async def test_the_welcome_lines_can_be_played_and_nothing_else_can(clips):
    member = await factories.MembershipFactory.create(role=Role.AGENT)
    client = await _client(member)

    for name in ("welcome", "choose"):
        clip = await client.get(_url(member, f"/intro/{name}"))
        assert clip.status_code == 200
        assert len(clip.content) > 1000

    assert (await client.get(_url(member, "/intro/other"))).status_code == 404


async def test_a_new_person_sees_the_welcome_and_the_defaults():
    member = await factories.MembershipFactory.create(role=Role.AGENT)

    body = (await (await _client(member)).get(_url(member, "/settings"))).json()

    assert body == {
        "voice_id": "jacqueline",
        "captions_on": True,
        "welcome_seen": False,
    }


async def test_settings_belong_to_one_person():
    first = await factories.MembershipFactory.create(role=Role.AGENT)
    second = await factories.MembershipFactory.create(
        role=Role.AGENT, organisation=first.organisation
    )
    client = await _client(first)

    saved = await client.patch(
        _url(first, "/settings"),
        json={"voice_id": "archie", "captions_on": False, "welcome_seen": True},
    )

    assert saved.json() == {
        "voice_id": "archie",
        "captions_on": False,
        "welcome_seen": True,
    }

    other = (await (await _client(second)).get(_url(second, "/settings"))).json()
    assert other == {
        "voice_id": "jacqueline",
        "captions_on": True,
        "welcome_seen": False,
    }


async def test_a_voice_outside_the_list_is_refused():
    member = await factories.MembershipFactory.create(role=Role.AGENT)

    response = await (await _client(member)).patch(
        _url(member, "/settings"),
        json={"voice_id": "db6b0ed5-d5d3-463d-ae85-518a07d3c2b4"},
    )

    assert response.status_code in (400, 422)
    assert await AssistantUserSettings.objects.acount() == 0


async def test_the_welcome_can_be_replayed():
    member = await factories.MembershipFactory.create(role=Role.AGENT)
    client = await _client(member)
    await client.patch(_url(member, "/settings"), json={"welcome_seen": True})

    again = await client.patch(_url(member, "/settings"), json={"welcome_seen": False})

    assert again.json()["welcome_seen"] is False


async def test_a_session_uses_the_voice_the_person_chose(control):  # noqa: F811
    member = await factories.MembershipFactory.create(role=Role.OWNER)
    client = await _client(member)
    await client.patch(_url(member, "/settings"), json={"voice_id": "arlo"})

    await client.post(_url(member, "/sessions"), json={"mode": "assistant"})

    assert control.dispatched[0][2]["voice"] == "12e85709-099c-480a-ba3e-875c41a9611a"


async def _thread_with(member, texts):
    thread = await assistant_thread_repository.get_or_create_by_id(
        thread_id=uuid.uuid4(),
        organisation_id=member.organisation_id,
        user_id=member.user_id,
    )
    for i, (role, text) in enumerate(texts):
        await AssistantMessage.objects.acreate(
            thread=thread, message_id=f"m{i}", role=role, text=text
        )

    return thread


async def test_a_new_thread_gets_an_introduction_without_a_model():
    member = await factories.MembershipFactory.create(role=Role.AGENT)

    async def never(_):
        raise AssertionError("no model for an empty thread")

    result = await VoiceGreetingService(
        principal=_principal(member), thread_id=None, write=never
    ).process()

    assert result == {"text": NEW_THREAD_GREETING, "continues": False}


async def test_a_thread_with_messages_gets_a_line_from_what_was_said():
    member = await factories.MembershipFactory.create(role=Role.AGENT)
    thread = await _thread_with(
        member,
        [("user", "How many refunds last week?"), ("assistant", "There were 12.")],
    )
    seen = []

    async def write(messages):
        seen.extend(messages)
        return "I can see we were looking at refunds. Shall we carry on?"

    result = await VoiceGreetingService(
        principal=_principal(member), thread_id=thread.id, write=write
    ).process()

    assert result["continues"] is True
    assert "refunds" in result["text"]
    assert seen == [("you", "How many refunds last week?"), ("Kora", "There were 12.")]


async def test_a_model_failure_falls_back_to_a_fixed_line():
    member = await factories.MembershipFactory.create(role=Role.AGENT)
    thread = await _thread_with(member, [("user", "hello")])

    async def broken(_):
        raise RuntimeError("model down")

    result = await VoiceGreetingService(
        principal=_principal(member), thread_id=thread.id, write=broken
    ).process()

    assert result == {"text": CONTINUE_GREETING, "continues": True}


async def test_someone_elses_thread_is_treated_as_empty():
    owner = await factories.MembershipFactory.create(role=Role.AGENT)
    stranger = await factories.MembershipFactory.create(
        role=Role.AGENT, organisation=owner.organisation
    )
    thread = await _thread_with(owner, [("user", "private question")])

    async def never(_):
        raise AssertionError("must not read another person's thread")

    result = await VoiceGreetingService(
        principal=_principal(stranger), thread_id=thread.id, write=never
    ).process()

    assert result["continues"] is False


def _principal(member):
    from types import SimpleNamespace

    return SimpleNamespace(
        organisation_id=member.organisation_id, user_id=member.user_id, role=member.role
    )
