"""Starting and ending a visitor's call, and every limit on it."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.db import OperationalError
from django.utils import timezone

from apps.public_demo.models import DemoCall
from apps.public_demo.tests.conftest import Gone

pytestmark = pytest.mark.integration


async def test_a_visitor_sees_only_what_the_page_needs(make_agent, api):
    await make_agent()
    (agent,) = await api().agents()
    assert agent == {
        "slug": "bank",
        "name": "Bank",
        "business": "",
        "description": "A sample business.",
        "suggestions": ["Hello"],
        "voice": "lindiwe",
    }


async def test_a_call_runs_the_published_version_as_a_demo(make_agent, api, media):
    agent = await make_agent()
    response = await api().start(voice="gemma")
    assert response.status_code == 201
    body = response.json()
    assert body["room_token"] and body["end_token"]
    assert body["max_call_seconds"] == 180

    sent = media.create_agent_dispatch.await_args.kwargs
    call = await DemoCall.objects.aget()
    assert sent["room_name"] == call.call_name
    metadata = sent["metadata"]
    assert metadata["simulation"] is True
    await agent.voice_agent.arefresh_from_db()
    published = agent.voice_agent.active_version_id
    assert metadata["voice_agent_version_id"] == str(published)
    assert metadata["demo"]["voice"] == "gemma"
    assert metadata["demo"]["max_call_seconds"] == 180
    assert set(metadata["demo"]["voices"]) >= {"gemma", "lindiwe"}


async def test_the_address_and_the_end_token_are_not_stored(make_agent, api):
    await make_agent()
    body = (await api("203.0.113.7").start()).json()
    call = await DemoCall.objects.aget()
    assert "203.0.113.7" not in str(call.__dict__)
    assert body["end_token"] not in str(call.__dict__)


async def test_without_a_choice_the_agents_own_voice_is_used(make_agent, api, media):
    await make_agent()
    await api().start()
    metadata = media.create_agent_dispatch.await_args.kwargs["metadata"]
    assert metadata["demo"]["voice"] == "lindiwe"


async def test_a_voice_we_do_not_offer_is_refused(make_agent, api, media):
    await make_agent()
    response = await api().start(voice="62ae83ad-4f6a-430b-af41-a9bede9286ca")
    assert response.status_code == 400
    media.create_agent_dispatch.assert_not_awaited()
    assert not await DemoCall.objects.aexists()


# Which agents may answer


async def test_when_it_is_off_nothing_is_offered_or_started(make_agent, api, demo):
    await make_agent()
    await demo(is_on=False)
    assert await api().agents() == []
    response = await api().start()
    assert response.status_code == 503
    assert response.json()["code"] == "demo_unavailable"


async def test_a_draft_is_never_offered_or_started(make_agent, api, media):
    await make_agent(publish=False)
    assert await api().agents() == []
    assert (await api().start()).status_code == 404
    media.create_agent_dispatch.assert_not_awaited()


async def test_an_agent_from_a_customers_workspace_is_never_used(
    make_agent, api, organisation, contact_centre, media
):
    await make_agent(workspace=(organisation, contact_centre))
    assert await api().agents() == []
    assert (await api().start()).status_code == 404
    media.create_agent_dispatch.assert_not_awaited()


@pytest.mark.parametrize(
    "unsafe",
    [
        {"tools": ["request_human_handoff"]},
        {"tools": ["raise_ticket"]},
        {"tools": ["verify_caller_identity"]},
        {"integration_tools": ["block_card"]},
        {"sub_agents": [{"name": "Other"}]},
        {"escalation_config": {"enable_escalation": True}},
        {"simulation_recording": True},
        {"recording_disclosure": "Recorded.", "read_recording_disclosure": True},
        {"pipeline": {"tts": {"provider": "openai", "model": "gpt-4o-mini-tts"}}},
    ],
)
async def test_an_agent_that_could_act_or_record_is_hidden_and_refused(
    make_agent, api, media, unsafe
):
    await make_agent(**unsafe)
    assert await api().agents() == []
    assert (await api().start()).status_code == 503
    media.create_agent_dispatch.assert_not_awaited()


# Limits


async def test_a_visitor_gets_three_calls_a_day(make_agent, api):
    await make_agent()
    visitor = api("203.0.113.7")
    for _ in range(3):
        assert (await visitor.start()).status_code == 201

    refused = await visitor.start()
    assert refused.status_code == 429
    assert refused.json()["code"] == "demo_visitor_limit"
    assert (await api("203.0.113.8").start()).status_code == 201

    await DemoCall.objects.aupdate(
        started_at=timezone.now() - timedelta(hours=25), ended_at=timezone.now()
    )
    assert (await visitor.start()).status_code == 201


async def test_moving_within_one_ipv6_connection_does_not_reset_the_limit(
    make_agent, api
):
    await make_agent()

    for host in range(1, 4):
        assert (await api(f"2001:db8:1:1::{host}").start()).status_code == 201

    assert (await api("2001:db8:1:1::9").start()).status_code == 429
    assert (await api("2001:db8:1:2::9").start()).status_code == 201


async def test_callers_without_an_address_share_one_limit(make_agent, api, demo):
    await demo(calls_per_visitor=1)
    await make_agent()
    assert (await api(None).start()).status_code == 201
    assert (await api(None).start()).status_code == 429


async def test_only_so_many_calls_at_once(make_agent, api, demo):
    await demo(calls_at_once=2)
    await make_agent()
    first = (await api("203.0.113.1").start()).json()
    assert (await api("203.0.113.2").start()).status_code == 201
    busy = await api("203.0.113.3").start()
    assert (busy.status_code, busy.json()["code"]) == (429, "demo_busy")

    await api().end(first["call_id"], first["end_token"])
    assert (await api("203.0.113.3").start()).status_code == 201


async def test_the_whole_site_has_a_daily_limit(make_agent, api, demo):
    await demo(calls_per_day=1)
    await make_agent()
    assert (await api("203.0.113.1").start()).status_code == 201
    refused = await api("203.0.113.2").start()
    assert refused.json()["code"] == "demo_daily_limit"


async def test_nothing_starts_when_calls_cannot_be_counted(make_agent, api, media):
    await make_agent()

    with (
        patch(
            "apps.public_demo.repositories.demo.DemoCallRepository.lock_limits",
            side_effect=OperationalError("database is down"),
        ),
        pytest.raises(OperationalError),
    ):
        await api().start()

    media.create_agent_dispatch.assert_not_awaited()


async def test_a_call_we_fail_to_start_frees_the_line_and_is_not_counted(
    make_agent, api, media, demo
):
    await demo(calls_per_visitor=1)
    await demo(calls_at_once=1)
    await make_agent()
    media.create_agent_dispatch.side_effect = ConnectionError("media server down")
    response = await api().start()
    assert (response.status_code, response.json()["code"]) == (503, "demo_unavailable")
    call = await DemoCall.objects.aget()
    assert call.end_reason == DemoCall.EndReason.NOT_STARTED

    media.create_agent_dispatch.side_effect = None
    assert (await api().start()).status_code == 201


# Ending


async def test_ending_needs_the_token_from_the_start(make_agent, api, media):
    await make_agent()
    body = (await api().start()).json()
    assert (await api().end(body["call_id"], "a-guess")).status_code == 404
    media.delete_room.assert_not_awaited()

    for _ in range(2):  # a repeat does nothing
        ended = await api().end(body["call_id"], body["end_token"])
        assert ended.status_code == 204

    call = await DemoCall.objects.aget()
    media.delete_room.assert_awaited_once_with(call.call_name)
    assert call.end_reason == DemoCall.EndReason.VISITOR


async def test_a_room_that_is_already_gone_still_frees_the_line(make_agent, api, media):
    await make_agent()
    body = (await api().start()).json()
    media.delete_room.side_effect = Gone()
    await api().end(body["call_id"], body["end_token"])
    assert (await DemoCall.objects.aget()).ended_at is not None


# Voices


async def test_voices_are_listed_and_samples_play(db, api):
    voices = (await api().get("/public/demo-voices")).json()
    assert {"id": "gemma", "name": "Gemma", "character": "Confident, British"} in voices

    with (
        patch("apps.assistant.services.voice.preferences.sample_key", return_value="k"),
        patch(
            "apps.assistant.services.voice.preferences.get_clip", return_value=b"mp3"
        ),
    ):
        sample = await api().get("/public/demo-voices/gemma/sample")

    assert sample.status_code == 200
    assert (await api().get("/public/demo-voices/nobody/sample")).status_code == 404
