"""Index one conversation for Ask Kora's search (ASK-CI-30, 31).

The chunks replace the conversation's old ones in one transaction, with
contact details masked. Vectors are written afterwards, outside the
transaction, and only when embeddings and a vector store are configured; a
failure there leaves keyword search working and is logged.
"""

import logging
from uuid import UUID

from django.contrib.postgres.search import SearchVector
from django.db import transaction
from django.utils import timezone

from apps.assistant.index.chunker import Chunk, Turn, speaker, summary_chunk, windows
from apps.assistant.models import InteractionChunk
from apps.assistant.tools.redaction import redact_result
from apps.common.db import atomic_core
from apps.integrations.knowledge import build_embedding_client
from apps.integrations.vector_store import build_chunk_index
from apps.interactions.analytics.metrics import HANDLED
from apps.interactions.models import (
    Interaction,
    InteractionAssignment,
    InteractionSummary,
)
from apps.interactions.services.reading.access import ListTranscriptsService

logger = logging.getLogger(__name__)

SEARCH_CONFIG = "english"
EMBED_BATCH = 64
CONVERSATION_KINDS = (InteractionChunk.Kind.TRANSCRIPT, InteractionChunk.Kind.MESSAGES)
ALL_KINDS = (InteractionChunk.Kind.SUMMARY, *CONVERSATION_KINDS)


async def _summary(interaction: Interaction) -> Chunk | None:
    summary = (
        await InteractionSummary.objects.filter(interaction=interaction)
        .exclude(executive_summary="")
        .order_by("-version")
        .afirst()
    )
    if summary is None:
        return None

    return summary_chunk(
        executive_summary=summary.executive_summary,
        primary_intent=summary.primary_intent,
        issue_category=summary.issue_category,
    )


async def _transcript_turns(interaction: Interaction) -> list[Turn]:
    rows = await ListTranscriptsService(
        interaction.organisation_id, interaction.id
    ).process()
    if not rows:
        return []

    turns = getattr(rows[0], "turns", None) or []
    if turns:
        return [
            Turn(speaker(turn["role"]), turn["text"], turn.get("at_seconds"))
            for turn in turns
            if turn.get("text")
        ]

    text = getattr(rows[0], "text", "") or ""
    return [Turn("", line, None) for line in text.splitlines() if line.strip()]


async def _message_turns(interaction: Interaction) -> list[Turn]:
    from apps.messaging.models import Message

    start = interaction.started_at or interaction.created_at
    return [
        Turn(
            speaker(direction),
            body,
            round(max((created - start).total_seconds(), 0.0), 1),
        )
        async for direction, body, created in Message.objects.filter(
            interaction=interaction
        )
        .exclude(body="")
        .order_by("created_at")
        .values_list("direction", "body", "created_at")
    ]


async def build_chunks(interaction: Interaction) -> list[Chunk]:
    chunks: list[Chunk] = []
    summary = await _summary(interaction)
    if summary:
        chunks.append(summary)

    if interaction.channel == Interaction.Channel.VOICE:
        chunks += windows(await _transcript_turns(interaction), kind="transcript")
    else:
        chunks += windows(await _message_turns(interaction), kind="messages")

    return [
        Chunk(c.kind, redact_result(c.text).value, c.t_start, c.t_end, c.times)
        for c in chunks
    ]


@atomic_core
def _replace(interaction_id: UUID, organisation_id: UUID, chunks: list[Chunk]):
    InteractionChunk.objects.filter(interaction_id=interaction_id).delete()

    rows = InteractionChunk.objects.bulk_create(
        InteractionChunk(
            organisation_id=organisation_id,
            interaction_id=interaction_id,
            kind=chunk.kind,
            position=position,
            t_start=chunk.t_start,
            t_end=chunk.t_end,
            line_times=list(chunk.times),
            text=chunk.text,
        )
        for position, chunk in enumerate(chunks)
    )

    InteractionChunk.objects.filter(interaction_id=interaction_id).update(
        search=SearchVector("text", config=SEARCH_CONFIG)
    )
    Interaction.objects.filter(id=interaction_id).update(indexed_at=timezone.now())

    return rows


async def _handlers(interaction_id) -> list[str]:
    return [
        str(membership_id)
        async for membership_id in InteractionAssignment.objects.filter(
            interaction_id=interaction_id, status__in=HANDLED
        )
        .values_list("agent__membership_id", flat=True)
        .distinct()
        if membership_id
    ]


async def _write_vectors(interaction: Interaction, rows: list[InteractionChunk]) -> str:
    """Replace this conversation's vectors in the search index.

    Old vectors are deleted first, so text that was edited or removed cannot be
    found. Returns ``off``, ``failed`` or ``written``. A failure is not raised,
    since word search still works without vectors.
    """

    index = build_chunk_index()
    client = build_embedding_client()
    if index is None or client is None:
        return "off"

    organisation_id = str(interaction.organisation_id)

    try:
        index.delete_interaction(
            organisation_id=organisation_id,
            interaction_id=str(interaction.id),
            kinds=tuple(kind.value for kind in ALL_KINDS),
        )

        handled_by = await _handlers(interaction.id)
        started = interaction.started_at or interaction.created_at
        for first in range(0, len(rows), EMBED_BATCH):
            batch = rows[first : first + EMBED_BATCH]
            vectors = await client.embed_many([row.text for row in batch])
            index.upsert(
                [
                    {
                        "id": str(row.id),
                        "organisation_id": organisation_id,
                        "interaction_id": str(interaction.id),
                        "kind": row.kind,
                        "channel": interaction.channel,
                        "started_at": int(started.timestamp()),
                        "is_simulation": interaction.is_simulation,
                        "handled_by": handled_by,
                        "embedding": vector,
                    }
                    for row, vector in zip(batch, vectors, strict=True)
                ]
            )
    except Exception:
        logger.warning(
            "interaction vectors failed interaction=%s", interaction.id, exc_info=True
        )
        return "failed"

    return "written"


async def index_interaction(*, interaction_id, organisation_id) -> dict:
    """Replace the conversation's chunks. Safe to run again at any time."""

    interaction = await Interaction.objects.aget(
        id=interaction_id, organisation_id=organisation_id
    )
    chunks = await build_chunks(interaction)
    rows = await _replace(interaction.id, interaction.organisation_id, chunks)
    vectors = await _write_vectors(interaction, rows)

    return {
        "interaction_id": str(interaction.id),
        "chunks": len(rows),
        "vectors": vectors,
    }


def delete_conversation_chunks(*, organisation_id, interaction_id) -> None:
    """Retention: the transcript is gone, so are the chunks quoting it.
    The summary chunk stays, like the summary itself. Sync: retention runs
    inside its own transaction."""

    InteractionChunk.objects.filter(
        organisation_id=organisation_id,
        interaction_id=interaction_id,
        kind__in=CONVERSATION_KINDS,
    ).delete()

    def delete_vectors():
        index = build_chunk_index()
        if index is None:
            return

        try:
            index.delete_interaction(
                organisation_id=str(organisation_id),
                interaction_id=str(interaction_id),
                kinds=tuple(kind.value for kind in CONVERSATION_KINDS),
            )
        except Exception:
            # Search re-reads every hit from Postgres, so a vector left behind
            # finds nothing; the next index of the conversation replaces it.
            logger.warning(
                "chunk vectors not deleted interaction=%s",
                interaction_id,
                exc_info=True,
            )

    # The vector store is a network call: never inside the purge's transaction.
    transaction.on_commit(delete_vectors)
