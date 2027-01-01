"""``POST /api/v1/assistant/agui`` and the threads API: access, limits, runs,
stop, disconnect, metering and history."""

import asyncio
import json
import uuid
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.test import AsyncClient, override_settings
from django.utils import timezone
from langchain_core.messages import AIMessage

from apps.assistant.agent import make_agent, set_agent_for_tests
from apps.assistant.models import AssistantMessage, AssistantRun, AssistantThread
from apps.assistant.services.runs import limits, projection
from apps.assistant.services.runs.run import active_runs
from apps.assistant.tests.fakes import (
    ScriptedModel,
    costed,
    route_to,
    run_input,
    scripted_graph,
    stub_agent_figures,
    tool_call,
)
from apps.billing.models import UsageEmissionAudit
from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

URL = "/api/v1/assistant/agui"
RUNTIME_KEY = "test-runtime-key"


def _use_agent(*replies, **graph_options) -> ScriptedModel:
    model = ScriptedModel(responses=list(replies), calls=[])
    set_agent_for_tests(make_agent(scripted_graph(model, **graph_options)))
    return model


@pytest.fixture(autouse=True)
def scripted_agent(monkeypatch):
    """Runs outlive their responses: a test that starts one waits for it
    with ``_runs_finished()`` before the test's event loop closes."""

    async def title(question):
        return f"About {question}"

    monkeypatch.setattr(projection, "model_title", title)
    _use_agent(*[AIMessage(content="Hello.")] * 4)
    cache.clear()
    active_runs.clear()
    yield
    set_agent_for_tests(None)


class User:
    def __init__(self, membership, token):
        self.membership = membership
        self.token = token
        self.org = str(membership.organisation_id)

    def threads_url(self, suffix=""):
        return f"/api/v1/{self.org}/assistant/threads{suffix}"


async def _user(role=OrganisationMembership.Role.AGENT, **membership) -> User:
    member = await factories.MembershipFactory.create(role=role, **membership)
    token = await aissue_hs256_token(
        subject=str(member.user_id),
        organisation_id=str(member.organisation_id),
        membership_id=str(member.id),
        role=member.role,
    )
    return User(member, token)


async def _token(role=OrganisationMembership.Role.AGENT):
    return (await _user(role)).token


async def _post(body, *, token=None, runtime_key=RUNTIME_KEY):
    headers = {"accept": "text/event-stream"}

    if runtime_key:
        headers["x-kora-runtime-key"] = runtime_key
    if token:
        headers["authorization"] = f"Bearer {token}"

    return await AsyncClient().post(
        URL, data=body, content_type="application/json", headers=headers
    )


def _api(user: User):
    return AuthenticatedTestAsyncClient(token=user.token)


def _body(thread_id=None, text="hi"):
    thread_id = thread_id or str(uuid.uuid4())
    return run_input(text, thread_id=thread_id).model_dump_json(by_alias=True)


async def _events(response):
    text = b"".join([chunk async for chunk in response.streaming_content]).decode()
    return [
        json.loads(line.removeprefix("data: "))
        for line in text.splitlines()
        if line.startswith("data: ")
    ]


async def _runs_finished():
    if active_runs:
        await asyncio.wait(list(active_runs), timeout=5)


# Access ---------------------------------------------------------------------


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


async def test_a_thread_id_that_is_not_a_uuid_is_rejected():
    response = await _post(_body("thread-1"), token=await _token())

    assert response.status_code == 400


async def test_another_users_thread_is_forbidden_even_in_the_same_organisation():
    first = await _user()
    colleague = await _user(organisation=first.membership.organisation)
    thread_id = str(uuid.uuid4())
    await _events(await _post(_body(thread_id), token=first.token))
    await _runs_finished()

    second = await _post(_body(thread_id), token=colleague.token)

    assert second.status_code == 403


# A run ----------------------------------------------------------------------


async def test_a_run_streams_and_is_recorded_projected_and_titled():
    user = await _user()
    thread_id = str(uuid.uuid4())

    response = await _post(_body(thread_id, "how is the queue"), token=user.token)

    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/event-stream")
    events = await _events(response)
    assert events[0]["type"] == "RUN_STARTED"
    assert events[-1]["type"] == "RUN_FINISHED"
    await _runs_finished()

    thread = await AssistantThread.objects.aget(id=thread_id)
    assert thread.user_id == user.membership.user_id
    assert thread.title == "About how is the queue"
    assert thread.last_message_at is not None

    roles = [
        message.role
        async for message in AssistantMessage.objects.filter(thread=thread).order_by(
            "created_at"
        )
    ]

    assert roles == ["user", "assistant"]
    run = await AssistantRun.objects.aget(thread=thread)
    assert run.status == AssistantRun.Status.COMPLETED
    assert run.duration_ms is not None
    assert run.finished_at is not None
    assert run.prompt_hash


async def test_token_usage_becomes_credits_and_one_usage_row():
    _use_agent(costed("Done.", input_tokens=1500, output_tokens=600))
    user = await _user()

    await _events(await _post(_body(), token=user.token))
    await _runs_finished()

    run = await AssistantRun.objects.aget(user_id=user.membership.user_id)
    assert (run.input_tokens, run.output_tokens, run.credits) == (1500, 600, 3)
    assert "scripted-model" in run.models_used
    row = await UsageEmissionAudit.objects.aget(organisation_id=user.org)
    assert row.metric_code == "assistant_tokens"
    assert row.idempotency_key == f"assistant_tokens_{run.id}"
    assert row.properties["credits"] == 3


@override_settings(ASSISTANT_DAILY_CREDIT_CAP=10)
async def test_over_the_daily_budget_answers_are_degraded_not_refused():
    model = _use_agent(AIMessage(content="Short answer."))
    user = await _user()
    earlier = await AssistantThread.objects.acreate(
        organisation_id=user.org, user_id=user.membership.user_id
    )
    await AssistantRun.objects.acreate(
        organisation_id=user.org,
        user_id=user.membership.user_id,
        thread=earlier,
        credits=10,
    )

    events = await _events(await _post(_body(), token=user.token))

    notices = [
        e for e in events if e["type"] == "CUSTOM" and e["name"] == "kora.notice"
    ]
    assert notices and notices[0]["value"]["kind"] == "degraded"
    assert events[-1]["type"] == "RUN_FINISHED"
    assert model.bound_tools == []
    await _runs_finished()
    run = await AssistantRun.objects.exclude(thread=earlier).aget()
    assert run.degraded


async def test_a_model_that_is_not_configured_ends_the_run_with_a_clear_error():
    from apps.ai_core.chat import LlmUnavailable

    class Unconfigured(ScriptedModel):
        def _generate(self, messages, *args, **kwargs):
            raise LlmUnavailable("no model")

    model = Unconfigured(responses=[AIMessage(content="never")], calls=[])
    set_agent_for_tests(make_agent(scripted_graph(model)))
    user = await _user()

    events = await _events(await _post(_body(), token=user.token))

    errors = [e for e in events if e["type"] == "RUN_ERROR"]
    assert errors and errors[0]["code"] == "ASSISTANT_MODEL_UNAVAILABLE"
    await _runs_finished()
    run = await AssistantRun.objects.aget()
    assert (run.status, run.error_code) == (
        AssistantRun.Status.FAILED,
        "ASSISTANT_MODEL_UNAVAILABLE",
    )


def _slow_router(started: asyncio.Event):
    async def router(messages):  # noqa: ARG001
        started.set()
        await asyncio.sleep(30)
        return "data"

    return router


async def test_stop_ends_a_running_answer_quickly():
    started = asyncio.Event()
    _use_agent(AIMessage(content="never"), router=_slow_router(started))
    user = await _user()
    thread_id = str(uuid.uuid4())
    response = await _post(_body(thread_id), token=user.token)
    reading = asyncio.create_task(_events(response))
    await asyncio.wait_for(started.wait(), 5)

    stop = await _api(user).post(user.threads_url(f"/{thread_id}/stop"))

    assert stop.status_code == 200
    events = await asyncio.wait_for(reading, 3)
    assert "RUN_FINISHED" not in [e["type"] for e in events]
    await _runs_finished()
    run = await AssistantRun.objects.aget(thread_id=thread_id)
    assert run.status == AssistantRun.Status.STOPPED
    # The thread is free for the next question.
    assert await limits.claim_thread_run(thread_id, "next")


async def test_a_run_finishes_after_the_client_disconnects():
    user = await _user()
    thread_id = str(uuid.uuid4())
    response = await _post(_body(thread_id), token=user.token)
    stream = aiter(response.streaming_content)
    await anext(stream)
    del stream, response  # the client went away after the first event

    await _runs_finished()

    run = await AssistantRun.objects.aget(thread_id=thread_id)
    assert run.status == AssistantRun.Status.COMPLETED
    assert await AssistantMessage.objects.filter(thread_id=thread_id).acount() == 2


# Limits ---------------------------------------------------------------------


async def test_a_second_run_on_a_busy_thread_is_refused():
    user = await _user()
    thread_id = str(uuid.uuid4())
    await _events(await _post(_body(thread_id), token=user.token))
    await _runs_finished()
    await limits.claim_thread_run(thread_id, "someone-else")

    response = await _post(_body(thread_id), token=user.token)

    assert response.status_code == 409


@override_settings(ASSISTANT_MAX_CONCURRENT_RUNS=0)
async def test_a_full_process_asks_the_client_to_retry():
    response = await _post(_body(), token=await _token())

    assert response.status_code == 429
    assert response["Retry-After"] == "5"


@override_settings(ASSISTANT_USER_MESSAGES_PER_10_MIN=1)
async def test_too_many_messages_are_rate_limited_with_retry_after():
    user = await _user()
    await _events(await _post(_body(), token=user.token))
    await _runs_finished()

    response = await _post(_body(), token=user.token)

    assert response.status_code == 429
    assert 0 < int(response["Retry-After"]) <= 600


# Threads API ----------------------------------------------------------------


async def test_threads_list_shows_only_my_threads_pinned_first():
    me = await _user()
    colleague = await _user(organisation=me.membership.organisation)
    now = timezone.now()
    older = await AssistantThread.objects.acreate(
        organisation_id=me.org,
        user_id=me.membership.user_id,
        title="older",
        last_message_at=now - timedelta(hours=2),
        pinned=True,
    )

    newer = await AssistantThread.objects.acreate(
        organisation_id=me.org,
        user_id=me.membership.user_id,
        title="newer",
        last_message_at=now,
    )

    await AssistantThread.objects.acreate(
        organisation_id=me.org, user_id=colleague.membership.user_id, title="theirs"
    )

    response = await _api(me).get(me.threads_url())

    assert response.status_code == 200
    ids = [item["id"] for item in response.json()["items"]]
    assert ids == [str(older.id), str(newer.id)]


async def test_create_rename_pin_and_archive_a_thread():
    me = await _user()
    client = _api(me)

    created = await client.post(me.threads_url(), json={"title": "Queues"})
    assert created.status_code == 201
    thread_id = created.json()["id"]

    patched = await client.patch(
        me.threads_url(f"/{thread_id}"),
        json={"title": "Queue health", "pinned": True, "archived": True},
    )

    assert patched.status_code == 200
    assert patched.json()["title"] == "Queue health"
    listed = await client.get(me.threads_url())
    assert listed.json()["items"] == []


async def test_another_users_thread_is_not_found_in_the_threads_api():
    me = await _user()
    colleague = await _user(organisation=me.membership.organisation)
    theirs = await AssistantThread.objects.acreate(
        organisation_id=me.org, user_id=colleague.membership.user_id
    )

    for response in (
        await _api(me).get(me.threads_url(f"/{theirs.id}/messages")),
        await _api(me).post(me.threads_url(f"/{theirs.id}/stop")),
        await _api(me).patch(
            me.threads_url(f"/{theirs.id}"),
            json={"title": "mine now"},
        ),
    ):
        assert response.status_code == 404


async def test_history_returns_the_thread_with_its_surfaces_in_place(monkeypatch):
    stub_agent_figures(monkeypatch)

    _use_agent(
        tool_call("analytics_by_agent", {"period": "last_30_days"}),
        tool_call("show", {"parts": [{"candidate": "c1"}]}),
        AIMessage(content="The billing agent escalates most."),
    )

    user = await _user(OrganisationMembership.Role.OWNER)
    thread_id = str(uuid.uuid4())
    question = "Escalation rate by agent last 30 days"
    await _events(await _post(_body(thread_id, question), token=user.token))
    await _runs_finished()

    response = await _api(user).get(user.threads_url(f"/{thread_id}/messages"))

    assert response.status_code == 200
    body = response.json()
    roles = [message["role"] for message in body["messages"]]
    assert roles == [
        "user",
        "assistant",  # the lookup
        "tool",
        "assistant",  # show
        "tool",
        "activity",  # the surface, right after show's result
        "assistant",
    ]

    surface = body["messages"][5]
    assert surface["id"].startswith("genui:")
    assert surface["activityType"] == "generative-ui-surface"
    # CopilotKit drops a surface whose status is not streaming, ready or error.
    assert surface["content"]["status"] == "ready"
    assert body["interrupt"] is None
    (entry,) = body["provenance"][body["messages"][0]["id"]]
    assert entry["tool"] == "analytics_by_agent"


async def test_history_reports_a_plan_waiting_for_approval():
    remind_at = (timezone.now() + timedelta(hours=1)).isoformat()
    _use_agent(
        tool_call("create_reminder", {"text": "Check Billing", "remind_at": remind_at}),
        router=route_to("action"),
    )
    user = await _user(OrganisationMembership.Role.OWNER)
    thread_id = str(uuid.uuid4())
    await _events(await _post(_body(thread_id, "pause it"), token=user.token))
    await _runs_finished()

    response = await _api(user).get(user.threads_url(f"/{thread_id}/messages"))

    assert response.json()["interrupt"]["kind"] == "plan"
    run = await AssistantRun.objects.aget(thread_id=thread_id)
    assert run.status == AssistantRun.Status.INTERRUPTED
