"""AK03 page context: the envelope, resolvers that re-check access, the note
the model reads, and the suggestions, feedback and delete endpoints."""

import json
import uuid

import pytest
from django.core.cache import cache
from langchain_core.messages import AIMessage, HumanMessage

from apps.assistant.agent import make_agent
from apps.assistant.context import envelope, pages
from apps.assistant.context import note as context_note
from apps.assistant.models import AssistantMessage, AssistantRun, AssistantThread
from apps.assistant.run_context import RunContext, set_current_run
from apps.assistant.services.runs import projection
from apps.assistant.services.runs.history import context_labels
from apps.assistant.tests.fakes import ScriptedModel, collect, run_input, scripted_graph
from apps.assistant.tests.test_tool_data import _member, _organisation, principal_for
from apps.common.permissions import permissions_for_role
from apps.common.security import SecurityContext
from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]


def _envelope(**fields) -> str:
    return json.dumps({"version": 1, "surface": "web", **fields})


# The envelope (ASK-CTX-01–04) ------------------------------------------------


def test_the_envelope_keeps_ids_and_drops_what_does_not_fit():
    raw = _envelope(
        route="/app/reports",
        page="reports",
        filters={"channel": ["voice"]},
        dateRange={"from": "2026-12-06", "to": "2026-12-12", "compare": "previous"},
        selection={"kind": "text", "text": "x" * 5000},
        unknown_key="ignored",
    )

    context = envelope.parse(raw)
    assert context is not None
    assert context.page == "reports"
    assert context.selection and len(context.selection.text or "") == 2000
    stored = context.stored()
    assert "text" not in stored["selection"]

    assert stored["dateRange"] == {
        "from": "2026-12-06",
        "to": "2026-12-12",
        "compare": "previous",
    }


def test_an_unknown_page_key_is_dropped_and_junk_is_no_context():
    context = envelope.parse(_envelope(route="/app/x", page="not-a-page"))
    assert context is not None and context.page is None
    assert envelope.parse("not json") is None
    assert envelope.parse(json.dumps(["a"])) is None
    # A bad part keeps the page and route.
    partial = envelope.parse(
        _envelope(route="/app/reports", page="reports", related="x")
    )
    assert partial is not None and partial.page == "reports"


def test_every_page_is_exported_and_suggestions_respect_tools():
    keys = {item["key"] for item in pages.registry_json()["pages"]}
    assert {"reports", "replay", "floor", "conversations", "ask"} <= keys
    agent_tools = {"analytics_summary", "search_interactions"}
    reports = pages.suggestions("reports", agent_tools)
    assert "Which AI agent needs attention?" not in reports["starters"]
    assert "What changed most vs last week?" in reports["starters"]
    assert pages.suggestions("unknown", set())["page"] == "ask"


# Resolvers (ASK-CTX-20, 21, 40) ---------------------------------------------


async def test_replay_context_tells_kora_about_the_call_on_screen():
    world = await _organisation()
    context = envelope.parse(
        _envelope(
            route="/app/interactions/[id]",
            page="replay",
            entity={"type": "interaction", "id": str(world.ada_call.id)},
        )
    )

    resolved = await context_note.resolve(
        context, principal_for(world.supervisor), "UTC"
    )

    assert resolved.label == "Conversation · Call with Chidi C."
    assert str(world.ada_call.id) in resolved.note
    assert "Chidi Customer" in resolved.note
    assert "get_transcript" in resolved.note
    assert "8031234567" not in resolved.note
    assert not resolved.denied


async def test_an_agent_on_a_colleagues_call_gets_cant_access():
    world = await _organisation()
    ada = principal_for(await _member(world.ada))

    context = envelope.parse(
        _envelope(
            page="replay",
            entity={"type": "interaction", "id": str(world.tunde_call.id)},
        )
    )

    resolved = await context_note.resolve(context, ada, "UTC")

    assert resolved.denied == ["interaction"]
    assert "I can't access that page's data" in resolved.note
    assert "Chidi" not in resolved.note
    assert resolved.stored["denied"] == ["interaction"]


@pytest.mark.parametrize("forged", ["other_org", "not_a_uuid", "missing"])
async def test_a_forged_entity_id_is_denied(forged):
    mine = await _organisation()
    theirs = await _organisation()
    record_id = {
        "other_org": str(theirs.ada_call.id),
        "not_a_uuid": "itr_123",
        "missing": str(uuid.uuid4()),
    }[forged]

    context = envelope.parse(
        _envelope(page="replay", entity={"type": "interaction", "id": record_id})
    )
    resolved = await context_note.resolve(
        context, principal_for(mine.supervisor), "UTC"
    )
    assert resolved.denied == ["interaction"]
    assert "Chidi" not in resolved.note


async def test_each_record_type_resolves_for_a_supervisor_and_hides_from_finance():
    world = await _organisation()
    customer = await factories.CustomerFactory.create(
        organisation=world.organisation, display_name="Ngozi Eze"
    )
    records = {
        "customer": str(customer.id),
        "queue": str(world.queue.id),
        "agent": str(world.ada.id),
        "team": str(world.team.id),
    }

    supervisor = principal_for(world.supervisor)

    finance = SecurityContext(
        user_id=str(world.supervisor.user_id),
        organisation_id=str(world.organisation.id),
        membership_id=str(world.supervisor.id),
        role="finance",
        scopes=list(permissions_for_role("finance")),
    )
    for kind, record_id in records.items():
        context = envelope.parse(_envelope(entity={"type": kind, "id": record_id}))
        allowed = await context_note.resolve(context, supervisor, "UTC")
        assert not allowed.denied, kind
        assert record_id in allowed.note, kind
        hidden = await context_note.resolve(context, finance, "UTC")
        assert hidden.denied == [kind], kind


async def test_the_voice_agent_resolver_needs_voice_agent_access():
    world = await _organisation()
    context = envelope.parse(
        _envelope(entity={"type": "voice_agent", "id": str(world.voice_agent.id)})
    )
    supervisor = await context_note.resolve(
        context, principal_for(world.supervisor), "UTC"
    )
    assert not supervisor.denied
    qa = await factories.MembershipFactory.create(
        organisation=world.organisation,
        role=OrganisationMembership.Role.QUALITY_ANALYST,
    )
    assert (await context_note.resolve(context, principal_for(qa), "UTC")).denied


def test_page_filters_become_tool_defaults():
    context = envelope.parse(
        _envelope(
            page="reports",
            filters={"channel": ["voice"]},
            dateRange={"from": "2026-12-06", "to": "2026-12-12"},
        )
    )

    assert context is not None
    lines = "\n".join(context_note._defaults(context))
    assert "channel = voice" in lines
    assert "2026-12-06 to 2026-12-12" in lines
    assert "defaults for tool arguments" in lines


# Through the graph (ASK-CTX-23, ASK-UX-11) ----------------------------------


async def test_a_page_change_is_noted_and_each_message_keeps_its_page():
    world = await _organisation()
    model = ScriptedModel(
        responses=[AIMessage(content="First."), AIMessage(content="Second.")],
        calls=[],
    )
    agent = make_agent(scripted_graph(model, router=_route("smalltalk")))
    run = RunContext(principal_for(world.supervisor))

    async def ask(text, context):
        set_current_run(run)
        try:
            await collect(
                agent.clone(),
                run_input(
                    text,
                    thread_id="ctx-1",
                    context=[{"description": "kora.page_context", "value": context}],
                ),
            )
        finally:
            set_current_run(None)

    await ask("hi", _envelope(page="reports", route="/app/reports"))

    await ask(
        "and here?",
        _envelope(
            page="queue",
            route="/app/supervisor/queues/[id]",
            entity={"type": "queue", "id": str(world.queue.id)},
        ),
    )

    first, second = model.calls[0], model.calls[-1]
    assert f"moved to: Queue · Queue {world.queue.name}" in second[-1].content
    assert "moved to" not in first[-1].content
    # What was already sent is sent again unchanged, so it can be reused.
    assert [m.content for m in second[: len(first)]] == [m.content for m in first]
    state = await agent.graph.aget_state({"configurable": {"thread_id": "ctx-1"}})
    labels = list(context_labels(state.values).values())
    assert labels == ["Reports", f"Queue · Queue {world.queue.name}"]
    user_ids = [m.id for m in state.values["messages"] if isinstance(m, HumanMessage)]
    assert state.values["contexts"][user_ids[1]]["context"]["entity"]["type"] == "queue"


def _route(kind):
    async def router(messages):  # noqa: ARG001
        return kind

    return router


async def test_projection_keeps_each_user_messages_context():
    world = await _organisation()
    thread = await AssistantThread.objects.acreate(
        organisation=world.organisation, user_id=world.supervisor.user_id, title="t"
    )
    question = HumanMessage(content="hi", id="u1")
    await projection.project_thread(
        thread,
        {
            "messages": [question, AIMessage(content="hello", id="a1")],
            "contexts": {"u1": {"label": "Reports", "context": {"page": "reports"}}},
        },
    )

    rows = {
        row.message_id: row
        async for row in AssistantMessage.objects.filter(thread=thread)
    }
    assert rows["u1"].context == {"page": "reports"}
    assert rows["a1"].context is None


# Endpoints ------------------------------------------------------------------


async def _client(role):
    member = await factories.MembershipFactory.create(role=role)
    token = await aissue_hs256_token(
        subject=str(member.user_id),
        organisation_id=str(member.organisation_id),
        membership_id=str(member.id),
        role=member.role,
    )
    return member, AuthenticatedTestAsyncClient(token=token)


async def test_suggestions_depend_on_the_page_and_the_role():
    cache.clear()
    member, client = await _client(OrganisationMembership.Role.SUPERVISOR)
    url = f"/api/v1/{member.organisation_id}/assistant/suggestions"
    response = await client.get(f"{url}?page=replay")
    assert response.status_code == 200
    assert response.json()["starters"][0] == "What happened on this call?"

    finance, finance_client = await _client(
        OrganisationMembership.Role.FINANCE_APPROVER
    )
    body = (
        await finance_client.get(
            f"/api/v1/{finance.organisation_id}/assistant/suggestions?page=replay"
        )
    ).json()

    assert body["starters"] == []


async def test_feedback_is_stored_on_the_users_own_answer_only():
    cache.clear()
    member, client = await _client(OrganisationMembership.Role.AGENT)
    thread = await AssistantThread.objects.acreate(
        organisation_id=member.organisation_id, user_id=member.user_id
    )
    await AssistantMessage.objects.acreate(
        thread=thread, message_id="a1", role="assistant", text="An answer."
    )
    url = f"/api/v1/{member.organisation_id}/assistant/messages/a1/feedback"
    response = await client.post(
        url,
        json={"rating": "down", "reason": "wrong_numbers"},
    )
    assert response.status_code == 200, response.content
    row = await AssistantMessage.objects.aget(thread=thread, message_id="a1")
    assert (row.rating, row.feedback_reason) == ("down", "wrong_numbers")
    assert row.feedback_at is not None

    other, other_client = await _client(OrganisationMembership.Role.AGENT)
    response = await other_client.post(
        f"/api/v1/{other.organisation_id}/assistant/messages/a1/feedback",
        json={"rating": "up"},
    )
    assert response.status_code == 404


async def test_deleting_a_thread_removes_its_content_but_keeps_its_usage():
    cache.clear()
    member, client = await _client(OrganisationMembership.Role.AGENT)
    thread = await AssistantThread.objects.acreate(
        organisation_id=member.organisation_id, user_id=member.user_id, title="Secret"
    )
    await AssistantMessage.objects.acreate(
        thread=thread, message_id="u1", role="user", text="private question"
    )

    await AssistantRun.objects.acreate(
        organisation_id=member.organisation_id,
        thread=thread,
        user_id=member.user_id,
        credits=7,
    )

    from apps.assistant.agent import set_agent_for_tests

    set_agent_for_tests(
        make_agent(scripted_graph(ScriptedModel(responses=[], calls=[])))
    )

    try:
        response = await client.delete(
            f"/api/v1/{member.organisation_id}/assistant/threads/{thread.id}"
        )
    finally:
        set_agent_for_tests(None)

    assert response.status_code == 204
    await thread.arefresh_from_db()
    assert thread.title == "" and thread.archived_at is not None
    assert not await AssistantMessage.objects.filter(thread=thread).aexists()
    assert await AssistantRun.objects.filter(thread=thread, credits=7).aexists()
    listed = await client.get(f"/api/v1/{member.organisation_id}/assistant/threads")
    assert listed.json()["count"] == 0
