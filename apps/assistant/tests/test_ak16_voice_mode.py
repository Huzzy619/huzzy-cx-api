"""Voice mode (AK16): spoken answers are written to be read aloud, and voice
time is timed by the server and charged against the daily cap."""

import json
from datetime import timedelta

import pytest
from django.test import override_settings
from django.utils import timezone
from langchain_core.messages import AIMessage

from apps.assistant.agent import make_agent
from apps.assistant.context import envelope
from apps.assistant.models import AssistantVoiceSession
from apps.assistant.prompts import compose
from apps.assistant.run_context import RunContext, set_current_run
from apps.assistant.services.runs import metering
from apps.assistant.tests.fakes import ScriptedModel, collect, run_input, scripted_graph
from apps.assistant.tests.test_ak15_voice import FakeControl, _client, _start, _url  # noqa: F401
from apps.assistant.tests.test_tool_data import _organisation, principal_for
from apps.identity.models import OrganisationMembership
from apps.telephony.services.livekit.media_plane import MediaPlane
from testkit import factories

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

Role = OrganisationMembership.Role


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


# What the model is told ------------------------------------------------------


def test_the_envelope_says_whether_the_question_was_spoken():
    assert envelope.parse(json.dumps({"page": "reports"})).modality == "text"
    assert envelope.parse(json.dumps({"modality": "voice"})).modality == "voice"
    assert envelope.parse(json.dumps({"modality": "shout"})).modality == "text"


def test_only_voice_turns_get_the_spoken_style():
    assert "read aloud" in compose(voice=True).text
    assert "read aloud" not in compose().text


def _route(kind):
    async def router(messages):  # noqa: ARG001
        return kind

    return router


async def test_a_spoken_question_gets_the_spoken_prompt_and_a_typed_one_does_not():
    world = await _organisation()
    model = ScriptedModel(
        responses=[AIMessage(content="Hello."), AIMessage(content="Hi.")], calls=[]
    )
    agent = make_agent(scripted_graph(model, router=_route("smalltalk")))
    run = RunContext(principal_for(world.supervisor))

    async def ask(text, thread, **fields):
        set_current_run(run)
        try:
            await collect(
                agent.clone(),
                run_input(
                    text,
                    thread_id=thread,
                    context=[
                        {
                            "description": "kora.page_context",
                            "value": json.dumps({"version": 1, **fields}),
                        }
                    ],
                ),
            )
        finally:
            set_current_run(None)

    await ask("hello", "voice-1", modality="voice")
    await ask("hello", "text-1")

    assert "read aloud" in model.calls[0][0].content
    assert "read aloud" not in model.calls[1][0].content


# Timing and charging ----------------------------------------------------------


def test_voice_is_charged_by_the_minute_and_dictation_by_a_quarter():
    assert metering.voice_credits_for(0) == 0
    assert metering.voice_credits_for(5) == 1
    assert metering.voice_credits_for(120) == 8
    assert metering.voice_credits_for(240, dictation=True) == 4


async def _end(member, room):
    return await (await _client(member)).post(_url(member, f"/sessions/{room}/end"))


async def test_ending_a_session_charges_the_servers_own_timing(control):
    member = await factories.MembershipFactory.create(role=Role.SUPERVISOR)
    room = (await _start(member)).json()["room"]
    await AssistantVoiceSession.objects.filter(room=room).aupdate(
        created_at=timezone.now() - timedelta(minutes=3)
    )

    ended = await _end(member, room)

    assert ended.status_code == 200
    assert 178 <= ended.json()["seconds"] <= 190
    assert ended.json()["credits"] == 12
    assert control.deleted == [room]
    again = await _end(member, room)
    assert again.json() == ended.json()
    assert control.deleted == [room]


async def test_a_session_is_never_charged_beyond_the_worker_cap(control):
    member = await factories.MembershipFactory.create(role=Role.OWNER)
    room = (await _start(member)).json()["room"]
    await AssistantVoiceSession.objects.filter(room=room).aupdate(
        created_at=timezone.now() - timedelta(hours=5)
    )

    assert (await _end(member, room)).json()["seconds"] == 1860


async def test_you_can_only_end_your_own_session(control):
    owner = await factories.MembershipFactory.create(role=Role.OWNER)
    org = await owner.organisation.__class__.objects.aget(id=owner.organisation_id)
    other = await factories.MembershipFactory.create(organisation=org, role=Role.AGENT)
    room = (await _start(owner)).json()["room"]

    assert (await _end(other, room)).status_code == 404
    assert await AssistantVoiceSession.objects.filter(
        room=room, ended_at__isnull=True
    ).aexists()


@override_settings(ASSISTANT_DAILY_CREDIT_CAP=10)
async def test_over_the_daily_budget_talking_stops_but_dictation_stays(control):
    member = await factories.MembershipFactory.create(role=Role.ADMIN)
    await AssistantVoiceSession.objects.acreate(
        organisation_id=member.organisation_id,
        user_id=member.user_id,
        room="assistant-old",
        mode="assistant",
        ended_at=timezone.now(),
        seconds=600,
        credits=40,
    )

    talking = await _start(member)
    typing = await _start(member, mode="dictation")

    assert talking.status_code == 429
    assert typing.status_code == 201
