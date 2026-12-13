"""``POST /api/v1/assistant/agui``: runtime key, user token, thread owner, stream."""

import json

import pytest
from django.core.cache import cache
from django.test import AsyncClient, override_settings
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from apps.assistant.agent import make_agent, set_agent_for_tests
from apps.assistant.graph import build_graph
from apps.assistant.tests.fakes import ScriptedModel, run_input
from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.tokens import aissue_hs256_token

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

URL = "/api/v1/assistant/agui"
RUNTIME_KEY = "test-runtime-key"


@pytest.fixture(autouse=True)
def scripted_agent():
    model = ScriptedModel(responses=[AIMessage(content="Hello.")] * 4, calls=[])
    set_agent_for_tests(make_agent(build_graph(lambda: model, InMemorySaver())))
    cache.clear()
    yield
    set_agent_for_tests(None)


async def _token(role=OrganisationMembership.Role.AGENT):
    membership = await factories.MembershipFactory.create(role=role)
    return await aissue_hs256_token(
        subject=str(membership.user_id),
        organisation_id=str(membership.organisation_id),
        membership_id=str(membership.id),
        role=membership.role,
    )


async def _post(body, *, token=None, runtime_key=RUNTIME_KEY):
    headers = {"accept": "text/event-stream"}
    if runtime_key:
        headers["x-kora-runtime-key"] = runtime_key
    if token:
        headers["authorization"] = f"Bearer {token}"
    return await AsyncClient().post(
        URL, data=body, content_type="application/json", headers=headers
    )


def _body(thread_id="thread-1"):
    return run_input("hi", thread_id=thread_id).model_dump_json(by_alias=True)


async def _events(response):
    text = b"".join([chunk async for chunk in response.streaming_content]).decode()
    return [
        json.loads(line.removeprefix("data: "))
        for line in text.splitlines()
        if line.startswith("data: ")
    ]


async def test_call_without_the_runtime_key_is_forbidden():
    response = await _post(_body(), token=await _token(), runtime_key=None)

    assert response.status_code == 403


async def test_call_with_a_wrong_runtime_key_is_forbidden():
    response = await _post(_body(), token=await _token(), runtime_key="guess")

    assert response.status_code == 403


async def test_call_without_a_user_token_is_unauthorised():
    response = await _post(_body())

    assert response.status_code == 401


async def test_call_with_a_bad_user_token_is_unauthorised():
    response = await _post(_body(), token="not-a-jwt")

    assert response.status_code == 401


@override_settings(ASSISTANT_RUNTIME_KEY="")
async def test_endpoint_is_off_without_a_runtime_key_setting():
    response = await _post(_body(), token=await _token())

    assert response.status_code == 404


async def test_invalid_body_is_rejected():
    response = await _post('{"messages": "nope"}', token=await _token())

    assert response.status_code == 400


async def test_signed_in_user_gets_an_ag_ui_event_stream():
    response = await _post(_body(), token=await _token())

    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/event-stream")
    events = await _events(response)
    assert events[0]["type"] == "RUN_STARTED"
    assert events[-1]["type"] == "RUN_FINISHED"


async def test_another_users_thread_is_forbidden():
    first = await _post(_body("shared-thread"), token=await _token())
    await _events(first)

    second = await _post(_body("shared-thread"), token=await _token())

    assert second.status_code == 403
