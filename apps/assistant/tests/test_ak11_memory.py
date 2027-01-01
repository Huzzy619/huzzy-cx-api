"""Memory and thread search (AK11).

Nothing is remembered without the user's yes; contact details, figures and
conversation content are refused; the same thing said twice is one memory;
memories expire, are private, and the most relevant reach the prompt;
remembered teams are checked against what the user may see now; thread
search finds only the user's own threads.
"""

import json
from datetime import timedelta

import pytest
from django.utils import timezone
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from apps.assistant import memory_chat, prompts
from apps.assistant.models import AssistantMemory, AssistantMessage, AssistantThread
from apps.assistant.services.personal import memory
from apps.common.permissions import permissions_for_role
from apps.common.security import SecurityContext
from apps.identity.models import OrganisationMembership
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

Role = OrganisationMembership.Role
db = pytest.mark.django_db(transaction=True)


def _principal(member) -> SecurityContext:
    return SecurityContext(
        user_id=str(member.user_id),
        organisation_id=str(member.organisation_id),
        membership_id=str(member.id),
        role=member.role,
        scopes=list(permissions_for_role(member.role)),
    )


async def _client(member) -> AuthenticatedTestAsyncClient:
    token = await aissue_hs256_token(
        subject=str(member.user_id),
        organisation_id=str(member.organisation_id),
        membership_id=str(member.id),
        role=member.role,
    )
    return AuthenticatedTestAsyncClient(token=token)


def _url(member, path: str) -> str:
    return f"/api/v1/{member.organisation_id}/assistant{path}"


async def _remember(member, text, *, consented=True, untrusted=(), refs=None):
    return await memory.remember(
        _principal(member),
        text=text,
        kind="fact",
        refs=refs,
        consented=consented,
        untrusted=list(untrusted),
    )


# Consent and safety -------------------------------------------------------------


def test_consent_comes_from_the_user_asking_or_saying_yes():
    asked = "Remember that I look after the Lagos team"
    question = "What do you remember about me?"
    confirm = AIMessage(
        content="",
        tool_calls=[{"id": "c1", "name": "confirm", "args": {"question": "Remember?"}}],
    )

    assert memory_chat.consented([], asked)
    assert not memory_chat.consented([], question)
    assert not memory_chat.consented([], "I look after the Lagos team")
    yes = ToolMessage(content=json.dumps({"yes": True}), tool_call_id="c1")
    no = ToolMessage(content=json.dumps({"yes": False}), tool_call_id="c1")
    assert memory_chat.consented([confirm, yes], "I look after the Lagos team")
    assert not memory_chat.consented([confirm, no], "I look after the Lagos team")
    # A yes to some other tool isn't a yes to remembering.
    other = ToolMessage(content=json.dumps({"yes": True}), tool_call_id="x")
    assert not memory_chat.consented([confirm, other], "I look after the Lagos team")


def test_unsafe_memories_are_refused():
    conversation = ["Customer said: my account number is long, please call me back"]

    assert memory.unsafe_reason("Email me at ada@example.com", []) is not None
    assert memory.unsafe_reason("My number is +234 803 555 0101", []) is not None
    assert memory.unsafe_reason("Our target is 85% AI resolution", []) is not None
    assert memory.unsafe_reason("Budget is ₦5m a month", []) is not None
    assert (
        memory.unsafe_reason("please call me back", conversation) is None
    )  # too short to be a copy

    assert (
        memory.unsafe_reason(
            "my account number is long, please call me back", conversation
        )
        is not None
    )

    assert memory.unsafe_reason("Show money in naira", []) is None
    assert memory.unsafe_reason("My week starts on Sunday", []) is None


@db
async def test_nothing_is_saved_without_a_yes_and_the_same_thing_is_one_memory():
    member = await factories.MembershipFactory.create(role=Role.SUPERVISOR)

    refused = await _remember(member, "I look after the Lagos team", consented=False)
    first = await _remember(member, "I look after the Lagos team")
    again = await _remember(member, "i look after the  Lagos team")
    figures = await _remember(member, "Our target is 85% AI resolution")

    assert refused["saved"] is False
    assert first["saved"] is True and again["updated"] is True
    assert figures["saved"] is False and "figures" in figures["reason"]
    rows = [m async for m in AssistantMemory.objects.filter(user_id=member.user_id)]
    assert len(rows) == 1
    left = rows[0].expires_at - timezone.now()
    assert timedelta(days=179) < left <= timedelta(days=180)


@db
async def test_remembered_teams_are_checked_against_what_the_user_may_see():
    supervisor = await factories.MembershipFactory.create(role=Role.SUPERVISOR)
    org = await supervisor.organisation.__class__.objects.aget(
        id=supervisor.organisation_id
    )
    finance = await factories.MembershipFactory.create(
        organisation=org, role=Role.FINANCE_APPROVER
    )
    team = await factories.TeamFactory.create(organisation=org, name="Lagos")
    elsewhere = await factories.TeamFactory.create(name="Other org")
    refs = [
        {"type": "team", "id": str(team.id)},
        {"type": "team", "id": str(elsewhere.id)},
    ]

    await _remember(supervisor, "My team is Lagos", refs=refs)
    await _remember(finance, "My team is Lagos", refs=refs)

    kept = await AssistantMemory.objects.aget(user_id=supervisor.user_id)
    dropped = await AssistantMemory.objects.aget(user_id=finance.user_id)
    assert kept.refs == [{"type": "team", "id": str(team.id), "label": "Lagos"}]
    assert dropped.refs == []
    # The team goes: the memory no longer points at it.
    await team.adelete()
    recalled = await memory.relevant(_principal(supervisor), "how is my team doing")
    assert recalled[0]["refs"] == []


@db
async def test_the_most_relevant_live_memories_reach_the_prompt():
    member = await factories.MembershipFactory.create(role=Role.SUPERVISOR)
    for text in (
        "I prefer short answers",
        "Show money in naira",
        "My week starts on Sunday",
        "I look after the billing queue",
        "Call the escalation desk the desk",
        "I like charts over tables",
    ):
        await _remember(member, text)

    expired = await _remember(member, "I look after the sales queue")
    await AssistantMemory.objects.filter(id=expired["id"]).aupdate(
        expires_at=timezone.now() - timedelta(days=1)
    )

    recalled = await memory.relevant(_principal(member), "how is the billing queue")
    texts = [m["text"] for m in recalled]

    assert len(recalled) == 5
    assert texts[0] == "I look after the billing queue"
    assert "I look after the sales queue" not in texts
    note = memory.memory_note(recalled)
    shown = prompts.message_note(memories=note)
    assert "<about_the_user>" in shown and "billing queue" in shown
    assert "call remember" in prompts.compose(memory=True).text
    # No user (graph tests): no memory tools to describe.
    assert "call remember" not in prompts.compose().text


@db
async def test_the_remember_tool_saves_only_when_the_user_asked():
    member = await factories.MembershipFactory.create(role=Role.SUPERVISOR)
    principal = _principal(member)
    stated = [HumanMessage(content="I look after the Lagos team", id="h1")]
    asked = [
        HumanMessage(content="Please remember I look after the Lagos team", id="h2")
    ]

    blocked = await memory_chat.run(
        "remember",
        {"text": "I look after the Lagos team"},
        principal,
        stated,
        [],
        "I look after the Lagos team",
    )

    saved = await memory_chat.run(
        "remember",
        {"text": "I look after the Lagos team"},
        principal,
        asked,
        [],
        str(asked[0].content),
    )

    listed = await memory_chat.run("list_memories", {}, principal, asked, [], "")

    assert json.loads(blocked)["saved"] is False
    assert json.loads(saved)["saved"] is True
    assert json.loads(listed)["items"][0]["text"] == "I look after the Lagos team"


# Routes -------------------------------------------------------------------------


@db
async def test_memories_are_private_editable_renewable_and_deletable():
    member = await factories.MembershipFactory.create(role=Role.SUPERVISOR)
    org = await member.organisation.__class__.objects.aget(id=member.organisation_id)
    other = await factories.MembershipFactory.create(organisation=org, role=Role.ADMIN)
    saved = await _remember(member, "Show money in naira")
    await AssistantMemory.objects.filter(id=saved["id"]).aupdate(
        expires_at=timezone.now() + timedelta(days=3)
    )
    mine, theirs = await _client(member), await _client(other)
    path = f"/memories/{saved['id']}"

    listed = await mine.get(_url(member, "/memories"))
    hidden = await theirs.get(_url(other, "/memories"))
    poke = await theirs.patch(_url(other, path), json={"text": "Mine now"})
    edited = await mine.patch(
        _url(member, path), json={"text": "Show money in naira, no kobo", "renew": True}
    )
    bad = await mine.patch(_url(member, path), json={"text": "Target 90% always"})
    deleted = await mine.delete(_url(member, path))

    assert listed.status_code == 200 and len(listed.json()["items"]) == 1
    assert hidden.json()["items"] == []
    assert poke.status_code == 404
    assert edited.status_code == 200
    assert edited.json()["text"] == "Show money in naira, no kobo"
    assert (
        edited.json()["expires_at"] > (timezone.now() + timedelta(days=170)).isoformat()
    )
    assert bad.status_code == 400
    assert deleted.status_code == 204
    assert not await AssistantMemory.objects.filter(id=saved["id"]).aexists()


@db
async def test_thread_search_finds_titles_and_messages_in_your_own_threads():
    member = await factories.MembershipFactory.create(role=Role.SUPERVISOR)
    org = await member.organisation.__class__.objects.aget(id=member.organisation_id)
    other = await factories.MembershipFactory.create(organisation=org, role=Role.ADMIN)
    titled = await AssistantThread.objects.acreate(
        organisation=org, user_id=member.user_id, title="Abandonment on Monday"
    )
    by_message = await AssistantThread.objects.acreate(
        organisation=org, user_id=member.user_id, title="Questions"
    )
    await AssistantMessage.objects.acreate(
        thread=by_message,
        message_id="m1",
        role="user",
        text="Why did abandonment rise?",
    )

    await AssistantThread.objects.acreate(
        organisation=org, user_id=member.user_id, title="Credits"
    )
    await AssistantThread.objects.acreate(
        organisation=org, user_id=other.user_id, title="Abandonment for admins"
    )

    response = await (await _client(member)).get(_url(member, "/threads?q=abandonment"))

    assert response.status_code == 200, response.content
    ids = {item["id"] for item in response.json()["items"]}
    assert ids == {str(titled.id), str(by_message.id)}
