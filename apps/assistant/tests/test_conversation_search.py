"""AK05 conversation intelligence against the database: chunking, indexing,
search scoped by organisation, own records and permission, retention purge,
the sweep, the worker route, and metrics_query matching Reports."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from asgiref.sync import sync_to_async
from django.db import transaction
from django.test import override_settings
from django.utils import timezone

from apps.assistant.index import chunker, sweep
from apps.assistant.index.chunker import Chunk, Turn
from apps.assistant.index.search import Scope, search
from apps.assistant.index.writer import _replace, index_interaction
from apps.assistant.models import InteractionChunk
from apps.assistant.tests.test_tool_data import principal_for, use
from apps.identity.models import OrganisationMembership
from apps.integrations.vector_store.base import ChunkFilter
from apps.integrations.vector_store.milvus import MilvusChunkIndex
from apps.interactions import retention
from apps.interactions.models import (
    CallTranscript,
    Interaction,
    InteractionAssignment,
    InteractionSummary,
)
from apps.messaging.models import Message, MessagingChannel
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient

Role = OrganisationMembership.Role
WORKER_TOKEN = "worker-token-for-ask-kora-index-tests"

# Chunking (no database) -------------------------------------------------------


@pytest.mark.unit
def test_windows_keep_whole_turns_overlap_and_their_times():
    turns = [
        Turn("Customer" if i % 2 else "Agent", f"turn {i} " + "word " * 60, i * 10.0)
        for i in range(30)
    ]

    windows = chunker.windows(turns, kind="transcript")

    assert len(windows) > 1

    for window in windows:
        assert len(window.text) <= chunker.WINDOW_CHARS + 400
        # Each line is a whole turn with its speaker.
        assert all(
            line.split(": ")[0] in {"Agent", "Customer"}
            for line in window.text.splitlines()
        )
        assert window.t_start is not None and window.t_end >= window.t_start

    # Windows overlap: the next one starts at or before the last one's end.
    assert windows[1].t_start <= windows[0].t_end
    # Every turn is in some window.
    assert "turn 29" in windows[-1].text


@pytest.mark.unit
def test_one_long_turn_is_a_window_alone_and_nothing_loops():
    turns = [Turn("Customer", "x" * 5000, 1.0), Turn("Agent", "ok", 2.0)]

    windows = chunker.windows(turns, kind="transcript")

    assert [w.t_start for w in windows] == [1.0, 2.0]


@pytest.mark.unit
def test_the_best_line_ignores_who_spoke():
    lines = ["Agent: Hello customer", "Customer: I was charged twice"]

    assert chunker.best_line(lines, "customer charged twice") == 1
    assert chunker.best_line(lines, "parcel") is None


@pytest.mark.unit
def test_the_summary_chunk_carries_its_topics_but_not_generic_ones():
    chunk = chunker.summary_chunk(
        executive_summary="Customer was charged twice.",
        primary_intent="billing_dispute",
        issue_category="general",
    )

    assert chunk is not None
    assert chunk.text == "Customer was charged twice.\nTopics: billing dispute"
    assert chunker.summary_chunk(executive_summary="  ") is None


def _filter(**fields):
    return ChunkFilter(kinds=("summary",), started_from=0, started_to=1, **fields)


@pytest.mark.unit
def test_a_vector_search_without_an_organisation_is_refused():
    with pytest.raises(ValueError):
        MilvusChunkIndex.expression(_filter(organisation_id=""))

    expression = MilvusChunkIndex.expression(
        _filter(organisation_id="org-1", handled_by="m-1")
    )
    assert 'organisation_id == "org-1"' in expression
    assert 'array_contains(handled_by, "m-1")' in expression


# Against the database ---------------------------------------------------------

pytestmark = [pytest.mark.integration, pytest.mark.django_db(transaction=True)]


async def _world():
    """Two organisations. In the first, Ada (an agent) took one call about a
    double charge; another call about delivery was the AI's alone."""

    organisation = await factories.OrganisationFactory.create()
    queue = await factories.QueueFactory.create(organisation=organisation)
    ada = await factories.AgentProfileFactory.create(organisation=organisation)
    supervisor = await factories.MembershipFactory.create(
        organisation=organisation, role=Role.SUPERVISOR
    )
    customer = await factories.CustomerFactory.create(
        organisation=organisation, display_name="Chidi Customer"
    )
    started = timezone.now() - timedelta(hours=2)

    async def call(text, summary, *, taken_by=None, org=organisation):
        interaction = await factories.InteractionFactory.create(
            organisation=org,
            queue=queue if org == organisation else None,
            customer=customer if org == organisation else None,
            status=Interaction.Status.COMPLETED,
            started_at=started,
            answered_at=started + timedelta(seconds=5),
            ended_at=started + timedelta(minutes=3),
        )

        if taken_by is not None:
            await InteractionAssignment.objects.acreate(
                interaction=interaction,
                agent=taken_by,
                queue=queue,
                status=InteractionAssignment.Status.ENDED,
            )

        await InteractionSummary.objects.acreate(
            organisation=org,
            interaction=interaction,
            executive_summary=summary,
        )

        await _replace(
            interaction.id,
            org.id,
            [
                Chunk("summary", summary),
                Chunk("transcript", text, 30.0, 60.0, (30.0, 60.0)),
            ],
        )

        return interaction

    other = await factories.OrganisationFactory.create()

    return SimpleNamespace(
        organisation=organisation,
        supervisor=supervisor,
        ada=ada,
        charge=await call(
            "Agent: How can I help?\nCustomer: I was charged twice for December.",
            "Customer disputed a double charge; refund issued.",
            taken_by=ada,
        ),
        delivery=await call(
            "Agent: Hello.\nCustomer: My parcel delivery is late again.",
            "Late delivery; AI agent rebooked the courier.",
        ),
        elsewhere=await call(
            "Customer: I was charged twice as well.",
            "Another tenant's double charge.",
            org=other,
        ),
    )


async def _ada(world):
    return principal_for(
        await OrganisationMembership.objects.aget(pk=world.ada.membership_id)
    )


def _scope(world):
    return Scope(
        organisation_id=world.organisation.id,
        kinds=("summary", "transcript", "messages"),
        start=timezone.now() - timedelta(days=1),
        end=timezone.now(),
    )


async def test_search_finds_what_was_said_in_this_organisation_only():
    world = await _world()

    chunks, found_by = await search("charged twice", _scope(world), limit=8)

    assert found_by == "keyword"
    assert {chunk.interaction_id for chunk in chunks} == {world.charge.id}


async def test_a_loose_question_still_finds_words_that_match():
    world = await _world()

    chunks, _ = await search("why are parcels late", _scope(world), limit=8)

    assert {chunk.interaction_id for chunk in chunks} == {world.delivery.id}


async def test_an_agent_searches_their_own_conversations_and_reads_summaries_only():
    world = await _world()

    result = await use(
        await _ada(world), "semantic_search_interactions", query="charge delivery"
    )

    assert {item["interaction_id"] for item in result["items"]} == {
        str(world.charge.id)
    }
    # Agents can't read transcripts, so they can't quote them either.
    assert {item["kind"] for item in result["items"]} == {"summary"}
    assert result["quotes_allowed"] is False


async def test_a_supervisor_gets_numbered_fenced_excerpts_with_their_time():
    world = await _world()

    result = await use(
        principal_for(world.supervisor),
        "semantic_search_interactions",
        query="charged twice",
    )

    excerpt = next(item for item in result["items"] if item["kind"] == "transcript")
    assert excerpt["n"] >= 1
    assert excerpt["t_start"] == 30.0
    # The customer's line matched: play from when they said it.
    assert excerpt["t_match"] == 60.0
    assert excerpt["text"].startswith("<customer_content>")
    assert result["quotes_allowed"] is True
    assert result["freshness"]["not_yet_searchable"] == 0


async def test_a_chat_is_indexed_from_its_messages():
    organisation = await factories.OrganisationFactory.create()
    chat = await factories.InteractionFactory.create(
        organisation=organisation,
        channel=Interaction.Channel.WEBCHAT,
        status=Interaction.Status.COMPLETED,
        started_at=timezone.now() - timedelta(minutes=30),
    )

    channel = await MessagingChannel.objects.acreate(
        organisation=organisation,
        contact_centre_id=chat.contact_centre_id,
        name="Web chat",
        channel_type=MessagingChannel.ChannelType.WEBCHAT,
        provider_type=MessagingChannel.ProviderType.GENERIC_WEBHOOK,
        status=MessagingChannel.Status.ACTIVE,
    )

    for direction, body in (
        ("inbound", "Where is my refund?"),
        ("outbound", "Sent today."),
    ):
        await Message.objects.acreate(
            organisation=organisation,
            interaction=chat,
            channel=channel,
            direction=direction,
            body=body,
        )

    result = await index_interaction(
        interaction_id=chat.id, organisation_id=organisation.id
    )

    assert result["chunks"] == 1
    chunk = await InteractionChunk.objects.aget(interaction=chat)
    assert chunk.kind == "messages"
    assert chunk.text == "Customer: Where is my refund?\nAgent: Sent today."
    await chat.arefresh_from_db()
    assert chat.indexed_at is not None


async def test_purging_a_transcript_removes_its_chunks_but_keeps_the_summary():
    world = await _world()
    await CallTranscript.objects.acreate(
        organisation=world.organisation,
        interaction=world.charge,
        format=CallTranscript.Format.JSON,
        status=CallTranscript.Status.AVAILABLE,
        retention_due_at=timezone.now() - timedelta(days=1),
    )

    # Retention locks the rows it purges: it runs in a transaction.
    purged = await sync_to_async(
        transaction.atomic(retention.purge_expired_transcripts)
    )()

    assert purged == 1

    kinds = [
        kind
        async for kind in InteractionChunk.objects.filter(
            interaction=world.charge
        ).values_list("kind", flat=True)
    ]

    assert kinds == ["summary"]
    # Another conversation's quotes are untouched.
    assert await InteractionChunk.objects.filter(
        interaction=world.delivery, kind="transcript"
    ).aexists()


async def test_the_sweep_indexes_finished_conversations_once():
    organisation = await factories.OrganisationFactory.create()
    call = await factories.InteractionFactory.create(
        organisation=organisation,
        status=Interaction.Status.COMPLETED,
        started_at=timezone.now() - timedelta(minutes=20),
        ended_at=timezone.now() - timedelta(minutes=15),
    )

    await InteractionSummary.objects.acreate(
        organisation=organisation,
        interaction=call,
        executive_summary="Asked for a refund.",
    )

    since = timezone.now() - sweep.RECENT

    first = await sweep.index_pending(
        limit=10, since=since, organisation_id=organisation.id
    )
    again = await sweep.index_pending(
        limit=10, since=since, organisation_id=organisation.id
    )

    assert first == {"indexed": 1, "failed": 0}
    assert again == {"indexed": 0, "failed": 0}


@override_settings(TEMPORAL_WORKER_TOKEN=WORKER_TOKEN)
async def test_the_worker_route_indexes_and_refuses_strangers():
    world = await _world()
    path = f"/api/v1/{world.organisation.id}/internal/assistant/index"
    body = {
        "interaction_id": str(world.delivery.id),
        "organisation_id": str(world.organisation.id),
    }

    stranger = await AuthenticatedTestAsyncClient(token="wrong").post(path, json=body)
    worker = AuthenticatedTestAsyncClient(token=WORKER_TOKEN)
    indexed = await worker.post(path, json=body)
    other_org = await worker.post(
        path, json=body | {"organisation_id": str(world.elsewhere.organisation_id)}
    )

    assert stranger.status_code == 401
    assert indexed.status_code == 200
    assert indexed.json()["interaction_id"] == str(world.delivery.id)
    assert other_org.status_code == 404


# metrics_query (ASK-CI-20) -------------------------------------------------------

EVERY_METRIC = [
    "conversations",
    "ai_resolved_rate",
    "escalated_rate",
    "abandoned_rate",
    "human_resolved_rate",
    "avg_handle_seconds",
    "quality_score",
]


async def test_metrics_query_matches_the_reports_figures_for_every_metric():
    from datetime import datetime

    from apps.interactions.analytics import metrics

    world = await _world()
    supervisor = principal_for(world.supervisor)

    for first in range(0, len(EVERY_METRIC), 4):
        wanted = EVERY_METRIC[first : first + 4]
        result = await use(
            supervisor, "metrics_query", metrics=wanted, period="last_7_days"
        )
        reports = await metrics.summary(
            world.organisation.id,
            datetime.fromisoformat(result["from"]),
            datetime.fromisoformat(result["to"]),
        )

        assert result["current"] == {key: reports[key] for key in wanted}

    assert result["freshness"]["still_processing"] == 0


async def test_groups_add_up_to_the_total_and_an_agent_sees_their_own():
    world = await _world()
    supervisor = principal_for(world.supervisor)

    grouped = await use(
        supervisor,
        "metrics_query",
        metrics=["conversations"],
        group_by="channel",
        compare_previous=True,
    )

    own = await use(await _ada(world), "metrics_query", metrics=["conversations"])

    assert grouped["current"]["conversations"] == 2
    assert sum(g["conversations"] for g in grouped["groups"]) == 2
    assert grouped["previous"] == {"conversations": 0}
    assert own["current"]["conversations"] == 1


# Customers and changes -------------------------------------------------------------


async def test_a_customers_history_is_their_conversations_with_summaries():
    world = await _world()
    supervisor = principal_for(world.supervisor)

    found = await use(supervisor, "find_customer", query="Chidi")
    history = await use(
        supervisor, "get_customer_history", customer_id=found["items"][0]["id"]
    )
    own = await use(
        await _ada(world), "get_customer_history", customer_id=found["items"][0]["id"]
    )

    assert {item["id"] for item in history["items"]} == {
        str(world.charge.id),
        str(world.delivery.id),
    }
    assert all(item["summary"] for item in history["items"])
    assert [item["id"] for item in own["items"]] == [str(world.charge.id)]


async def test_change_events_list_publishes_for_those_who_may_see_them():
    world = await _world()
    agent = await factories.VoiceAgentFactory.create(
        organisation=world.organisation, name="Billing agent"
    )
    await factories.VoiceAgentVersionFactory.create(
        voice_agent=agent, version=4, published_at=timezone.now() - timedelta(days=1)
    )
    qa = await factories.MembershipFactory.create(
        organisation=world.organisation, role=Role.QUALITY_ANALYST
    )

    seen = await use(principal_for(world.supervisor), "change_events")
    hidden = await use(principal_for(qa), "change_events")

    assert [item["title"] for item in seen["items"]] == [
        "Billing agent version 4 published"
    ]
    assert hidden["items"] == []
