"""AK06 live awareness: the line buffer, watchers, the rolling summary job,
risk signals, who may follow a call, the live tools, the worker's line route,
chat lines, and the workspace socket's ``watch`` frame."""

import asyncio
import time
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.test import override_settings
from django.utils import timezone

from apps.agents.consumers_workspace import WorkspaceConsumer
from apps.assistant.live import access, lines, summary, watchers
from apps.assistant.live.risk import signals
from apps.assistant.live.summary import LiveSummary
from apps.assistant.tests.test_tool_data import principal_for, use
from apps.common.exceptions import NotFoundError
from apps.identity.models import OrganisationMembership
from apps.interactions.models import Interaction, InteractionAssignment
from apps.messaging.models import Message, MessagingChannel
from apps.voice_agents.tokens import issue_voice_worker_token
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token
from testkit.ws import open_socket

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]

Role = OrganisationMembership.Role
SECRET = "ask-kora-live-test-secret"
AUTH = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    AUTH_TOKEN_ALGORITHM="HS256",
)


class FakeModel:
    """Stands in for the fast model; counts summaries made."""

    def __init__(self, sentiment="negative", trend="worsening"):
        self.calls = 0
        self.result = LiveSummary(
            lines=["Charged twice.", "Agent is checking."],
            sentiment=sentiment,
            trend=trend,
        )

    def with_structured_output(self, schema):
        return self

    async def ainvoke(self, messages):
        self.calls += 1
        return self.result


async def say(interaction_id, role, text, at=None):
    await lines.record_line(interaction_id=interaction_id, role=role, text=text, at=at)


async def _floor():
    """A supervisor, two agents and a live call Ada is taking in the billing
    queue, plus a call nobody has taken yet."""

    organisation = await factories.OrganisationFactory.create()
    queue = await factories.QueueFactory.create(
        organisation=organisation, name="Billing", max_wait_seconds=60
    )

    async def agent(name):
        user = await factories.UserFactory.create(full_name=name)
        return await factories.AgentProfileFactory.create(
            organisation=organisation, user=user
        )

    ada, tunde = await agent("Ada Obi"), await agent("Tunde Bello")
    supervisor = await factories.MembershipFactory.create(
        organisation=organisation, role=Role.SUPERVISOR
    )
    admin = await factories.MembershipFactory.create(
        organisation=organisation, role=Role.ADMIN
    )
    customer = await factories.CustomerFactory.create(
        organisation=organisation, display_name="Chidi Customer"
    )

    async def live_call(minutes_ago, status=Interaction.Status.IN_PROGRESS):
        return await factories.InteractionFactory.create(
            organisation=organisation,
            queue=queue,
            customer=customer,
            status=status,
            started_at=timezone.now() - timedelta(minutes=minutes_ago),
        )

    adas_call = await live_call(4)
    await InteractionAssignment.objects.acreate(
        interaction=adas_call,
        agent=ada,
        queue=queue,
        status=InteractionAssignment.Status.ACCEPTED,
    )

    waiting_call = await live_call(5, Interaction.Status.QUEUED)
    await InteractionAssignment.objects.acreate(
        interaction=waiting_call,
        agent=tunde,
        queue=queue,
        status=InteractionAssignment.Status.OFFERED,
    )

    return SimpleNamespace(
        organisation=organisation,
        queue=queue,
        ada=ada,
        tunde=tunde,
        supervisor=supervisor,
        admin=admin,
        adas_call=adas_call,
        waiting_call=waiting_call,
    )


async def _member(profile):
    return await OrganisationMembership.objects.aget(pk=profile.membership_id)


# The line buffer ------------------------------------------------------------------


async def test_lines_are_kept_in_order_masked_and_bounded(monkeypatch):
    interaction_id = str(uuid4())
    monkeypatch.setattr(lines, "MAX_LINES", 5)

    for n in range(8):
        await say(interaction_id, "user" if n % 2 else "assistant", f"line {n}")

    await say(interaction_id, "user", "Call me on +2348031234567")

    recent = lines.recent(interaction_id, limit=20)

    assert [line["text"] for line in recent[:4]] == [
        "line 4",
        "line 5",
        "line 6",
        "line 7",
    ]

    assert recent[-1]["speaker"] == "Customer"
    assert "2348031234567" not in recent[-1]["text"]
    # Everything said is counted, also what fell out of the buffer.
    assert lines.said(interaction_id) == 9


async def test_lines_older_than_the_window_are_dropped(monkeypatch):
    interaction_id = str(uuid4())
    await say(interaction_id, "user", "old")
    assert [line["text"] for line in lines.recent(interaction_id)] == ["old"]

    later = time.time() + lines.WINDOW_SECONDS + 1
    monkeypatch.setattr(lines.time, "time", lambda: later)
    assert lines.recent(interaction_id) == []


# Watchers and the summary job ---------------------------------------------------


async def test_two_viewers_cost_one_summary_and_it_stops_when_they_leave():
    floor = await _floor()
    call = str(floor.adas_call.id)
    model = FakeModel()

    for n in range(summary.EVERY_LINES):
        await say(call, "user", f"I was charged twice, line {n}")

    watchers.watch(call, "socket-1")
    watchers.watch(call, "socket-2")
    assert watchers.viewers(call) == 2

    first = await summary.refresh_watched(model_factory=lambda: model)
    again = await summary.refresh_watched(model_factory=lambda: model)

    assert first["refreshed"] == 1 and again["refreshed"] == 0
    assert model.calls == 1
    state = summary.current(call)
    assert state["sentiment"] == "negative" and state["said"] == summary.EVERY_LINES

    watchers.unwatch(call, "socket-1")
    watchers.unwatch(call, "socket-2")

    for n in range(summary.EVERY_LINES):
        await say(call, "user", f"more {n}")

    await summary.refresh_watched(model_factory=lambda: model)
    assert model.calls == 1
    assert call not in watchers.watched()


async def test_an_ended_call_is_not_summarised():
    floor = await _floor()
    call = str(floor.adas_call.id)
    model = FakeModel()

    for n in range(summary.EVERY_LINES):
        await say(call, "user", f"line {n}")

    watchers.watch(call, "socket-1")
    floor.adas_call.status = Interaction.Status.COMPLETED
    await floor.adas_call.asave(update_fields=["status"])

    result = await summary.refresh_watched(model_factory=lambda: model)

    assert result["refreshed"] == 0 and model.calls == 0
    watchers.unwatch(call, "socket-1")


def test_a_summary_is_due_after_eight_lines_or_thirty_seconds():
    now = 1000.0
    assert summary.is_due(None, 1, now)
    assert not summary.is_due(None, 0, now)
    state = {"said": 3, "at": now - 5}
    assert not summary.is_due(state, 3, now)
    assert not summary.is_due(state, 4, now)
    assert summary.is_due(state, 3 + summary.EVERY_LINES, now)
    assert summary.is_due({"said": 3, "at": now - 31}, 4, now)


# Risk signals ---------------------------------------------------------------------


def test_signals_give_readable_reasons():
    found = signals(
        handled_by="waiting",
        elapsed_seconds=400,
        lines=[{"speaker": "Customer", "text": "Can I talk to a real person?"}],
        summary={"sentiment": "negative", "trend": "worsening"},
        failed_tools=2,
        typical_seconds=120,
        wait_limit_seconds=60,
    )

    reasons = {signal.key: signal.reason for signal in found}

    assert set(reasons) == {
        "asks_for_person",
        "sentiment",
        "tool_failures",
        "long_wait",
        "long_call",
    }

    assert reasons["sentiment"].endswith("(AI-judged)")
    assert reasons["long_wait"] == "Waiting 7m for a person"


def test_a_calm_short_call_has_no_signals():
    assert (
        signals(
            handled_by="ai",
            elapsed_seconds=60,
            lines=[
                {"speaker": "Agent", "text": "Shall I put you through to an agent?"}
            ],
            summary={"sentiment": "neutral", "trend": "steady"},
            failed_tools=1,
            typical_seconds=120,
            wait_limit_seconds=None,
        )
        == []
    )


# Who may follow a call ---------------------------------------------------------------


async def test_floor_readers_and_the_handler_may_follow_a_call():
    floor = await _floor()
    call = floor.adas_call.id
    other = await factories.MembershipFactory.create(role=Role.SUPERVISOR)

    assert await access.can_follow(principal_for(floor.supervisor), call)
    assert await access.can_follow(principal_for(await _member(floor.ada)), call)
    assert not await access.can_follow(principal_for(await _member(floor.tunde)), call)
    assert not await access.can_follow(principal_for(floor.admin), call)
    assert not await access.can_follow(principal_for(other), call)


# Live tools -----------------------------------------------------------------------


async def test_the_floor_ranks_the_call_that_needs_attention_first(monkeypatch):
    floor = await _floor()
    monkeypatch.setattr(summary, "_fast_model", FakeModel)
    await say(floor.adas_call.id, "user", "I want to speak to a manager now")

    data = await use(principal_for(floor.supervisor), "floor_snapshot")

    assert data["live_count"] == 2
    assert data["needs_attention"] == 2
    top = data["live"][0]
    assert top["interaction_id"] == str(floor.adas_call.id)
    assert top["signals"][0]["reason"] == "Customer asked for a person"
    waiting = data["live"][1]
    assert waiting["handled_by"] == "waiting"
    assert waiting["signals"][0]["key"] == "long_wait"
    assert data["as_of"]


async def test_live_interaction_for_the_supervisor_and_the_handler(monkeypatch):
    floor = await _floor()
    monkeypatch.setattr(summary, "_fast_model", FakeModel)
    await say(floor.adas_call.id, "user", "I was charged twice")
    await say(floor.adas_call.id, "assistant", "Let me check")

    seen = await use(
        principal_for(floor.supervisor),
        "live_interaction",
        interaction_id=str(floor.adas_call.id),
    )

    assert seen["live"] is True
    assert seen["handled_by"] == "person" and seen["agent_name"] == "Ada Obi"
    assert "<customer_content>" in seen["lines"]
    assert seen["summary"]["sentiment"] == "negative"

    ada = principal_for(await _member(floor.ada))
    mine = await use(ada, "live_interaction", interaction_id=str(floor.adas_call.id))
    assert mine["recent_lines"][-1]["text"] == "Let me check"

    tunde = principal_for(await _member(floor.tunde))

    with pytest.raises(NotFoundError):
        await use(tunde, "live_interaction", interaction_id=str(floor.adas_call.id))

    with pytest.raises(LookupError):
        await use(tunde, "floor_snapshot")


async def test_an_ended_call_says_so():
    floor = await _floor()
    floor.adas_call.status = Interaction.Status.COMPLETED
    await floor.adas_call.asave(update_fields=["status"])

    data = await use(
        principal_for(floor.supervisor),
        "live_interaction",
        interaction_id=str(floor.adas_call.id),
    )

    assert data["live"] is False and "get_transcript" in data["note"]


async def test_queue_status_and_presence_now():
    floor = await _floor()
    supervisor = principal_for(floor.supervisor)

    queue = await use(supervisor, "queue_status", queue_id=str(floor.queue.id))
    people = await use(supervisor, "agent_presence")
    ada = await use(supervisor, "agent_presence", agent_id=str(floor.ada.id))

    assert queue["name"] == "Billing" and queue["waiting"] == 1
    assert queue["target_wait_seconds"] == 60
    assert {row["name"] for row in people["items"]} == {"Ada Obi", "Tunde Bello"}
    assert [row["name"] for row in ada["items"]] == ["Ada Obi"]

    with pytest.raises(NotFoundError):
        await use(supervisor, "queue_status", queue_id=str(uuid4()))


async def test_admins_have_no_live_tools():
    floor = await _floor()
    with pytest.raises(LookupError):
        await use(principal_for(floor.admin), "floor_snapshot")


# Lines in: the voice worker and chats -------------------------------------------------


async def test_the_worker_posts_a_line_for_its_own_session(voice_session):
    with override_settings(**AUTH):
        token, _ = issue_voice_worker_token(
            organisation_id=str(voice_session.organisation_id),
            voice_agent_id=None,
            session_id=str(voice_session.id),
        )
        response = await AuthenticatedTestAsyncClient(token=token).post(
            f"/api/v1/{voice_session.organisation_id}/internal/voice/sessions/"
            f"{voice_session.id}/lines",
            json={"role": "user", "text": "Hello there", "spoken_at": time.time()},
        )

    assert response.status_code == 202, response.content
    recent = lines.recent(voice_session.interaction_id)
    assert recent[-1]["speaker"] == "Customer"
    assert recent[-1]["text"] == "Hello there"


async def test_a_chat_message_becomes_a_live_line():
    floor = await _floor()
    chat = floor.adas_call
    channel = await MessagingChannel.objects.acreate(
        organisation=floor.organisation,
        contact_centre_id=chat.contact_centre_id,
        name="Web chat",
        channel_type=MessagingChannel.ChannelType.WEBCHAT,
        provider_type=MessagingChannel.ProviderType.GENERIC_WEBHOOK,
        status=MessagingChannel.Status.ACTIVE,
    )

    await Message.objects.acreate(
        organisation=floor.organisation,
        interaction=chat,
        channel=channel,
        direction="inbound",
        body="Is my order on the way?",
    )

    recent = lines.recent(chat.id)
    assert [(line["speaker"], line["text"]) for line in recent] == [
        ("Customer", "Is my order on the way?")
    ]


# The workspace socket's watch frame ---------------------------------------------------


async def _socket(membership):
    token = await aissue_hs256_token(
        subject=str(membership.user_id),
        organisation_id=str(membership.organisation_id),
        secret=SECRET,
    )

    socket = await open_socket(WorkspaceConsumer.as_asgi(), "/ws/v1/workspace", token)
    await socket.receive_json_from()  # presence hello

    return socket


async def _frame(socket, kind):
    """The next frame of this type, skipping floor and workspace updates."""

    for _ in range(10):
        frame = await socket.receive_json_from(timeout=5)
        if frame["type"] == kind:
            return frame
    raise AssertionError(f"no {kind} frame")


async def test_a_supervisor_watches_a_call_and_gets_its_lines():
    floor = await _floor()
    call = str(floor.adas_call.id)
    await say(call, "user", "Before you joined")

    with override_settings(**AUTH):
        socket = await _socket(floor.supervisor)
        await socket.send_json_to(
            {"type": "watch", "payload": {"interaction_id": call}}
        )
        ok = await _frame(socket, "watch.ok")
        assert ok["payload"]["lines"][-1]["text"] == "Before you joined"
        assert watchers.viewers(call) == 1

        await say(call, "assistant", "How can I help?")
        delta = await _frame(socket, "transcript.delta")
        assert delta["payload"]["line"]["text"] == "How can I help?"

        await socket.send_json_to(
            {"type": "unwatch", "payload": {"interaction_id": call}}
        )
        await asyncio.sleep(0.2)
        assert watchers.viewers(call) == 0
        await socket.disconnect()


async def test_an_agent_cannot_watch_a_call_they_are_not_on():
    floor = await _floor()
    with override_settings(**AUTH):
        socket = await _socket(await _member(floor.tunde))
        await socket.send_json_to(
            {"type": "watch", "payload": {"interaction_id": str(floor.adas_call.id)}}
        )
        error = await _frame(socket, "error")
        assert error["payload"]["code"] == "forbidden"
        assert watchers.viewers(floor.adas_call.id) == 0
        await socket.disconnect()
