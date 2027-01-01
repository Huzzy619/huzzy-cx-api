"""Search conversations by meaning (ASK-CI-32, 33).

Two rankings are fused: full-text matching in Postgres, always available, and
vector similarity when embeddings and a vector store are configured. Whatever
either returns, the chunks are read back from Postgres with every access rule
applied again: the organisation, the user's own conversations for agents,
which chunk kinds they may read, the date range and test calls. So a vector
store filter can narrow results but never widen them.
"""

import logging
from dataclasses import dataclass
from datetime import datetime

from django.contrib.postgres.search import SearchQuery, SearchRank
from django.db.models import Exists, F, OuterRef, Q

from apps.assistant.index.writer import SEARCH_CONFIG
from apps.assistant.models import InteractionChunk
from apps.integrations.knowledge import build_embedding_client
from apps.integrations.vector_store import ChunkFilter, build_chunk_index
from apps.interactions.analytics.metrics import HANDLED
from apps.interactions.models import InteractionAssignment

logger = logging.getLogger(__name__)

POOL = 40  # candidates from each ranking
RRF_K = 60  # reciprocal rank fusion constant
PER_CONVERSATION = 2  # chunks kept from one conversation


@dataclass(frozen=True)
class Scope:
    """What this user's search may return."""

    organisation_id: str
    kinds: tuple[str, ...]
    start: datetime
    end: datetime
    own_membership_id: str | None = None  # set for agents
    channel: str | None = None
    include_simulation: bool = False


def _allowed(scope: Scope):
    qs = InteractionChunk.objects.filter(
        organisation_id=scope.organisation_id, kind__in=scope.kinds
    ).filter(
        Q(
            interaction__started_at__gte=scope.start,
            interaction__started_at__lt=scope.end,
        )
        | Q(
            interaction__started_at__isnull=True,
            interaction__created_at__gte=scope.start,
            interaction__created_at__lt=scope.end,
        )
    )

    if not scope.include_simulation:
        qs = qs.filter(interaction__is_simulation=False)
    if scope.channel:
        qs = qs.filter(interaction__channel=scope.channel)

    if scope.own_membership_id:
        handled = InteractionAssignment.objects.filter(
            interaction_id=OuterRef("interaction_id"),
            agent__membership_id=scope.own_membership_id,
            status__in=HANDLED,
        )
        qs = qs.filter(Exists(handled))

    return qs


def _terms(query: str) -> SearchQuery | None:
    words = [word for word in query.split() if any(c.isalnum() for c in word)]
    if not words:
        return None

    combined = SearchQuery(words[0], config=SEARCH_CONFIG)
    for word in words[1:]:
        combined |= SearchQuery(word, config=SEARCH_CONFIG)

    return combined


async def _keyword(query: str, scope: Scope) -> list[str]:
    """Every word must match first; if that finds too little, any word may."""

    found: list[str] = []
    for search in (
        SearchQuery(query, search_type="websearch", config=SEARCH_CONFIG),
        _terms(query),
    ):
        if search is None:
            continue

        async for chunk_id in (
            _allowed(scope)
            .filter(search=search)
            .annotate(rank=SearchRank(F("search"), search))
            .order_by("-rank")
            .values_list("id", flat=True)[:POOL]
        ):
            if str(chunk_id) not in found:
                found.append(str(chunk_id))

        if len(found) >= POOL // 2:
            break

    return found


async def _vector(query: str, scope: Scope) -> list[str]:
    index = build_chunk_index()
    client = build_embedding_client()
    if index is None or client is None:
        return []

    try:
        vector = await client.embed(query)
        return index.search(
            vector=vector,
            where=ChunkFilter(
                organisation_id=scope.organisation_id,
                kinds=scope.kinds,
                started_from=int(scope.start.timestamp()),
                started_to=int(scope.end.timestamp()),
                include_simulation=scope.include_simulation,
                channel=scope.channel,
                handled_by=scope.own_membership_id,
            ),
            limit=POOL,
        )
    except Exception:
        # Keyword results still answer; say so in the logs, not to the user.
        logger.warning("conversation vector search failed", exc_info=True)
        return []


def fuse(*rankings: list[str]) -> list[str]:
    """Reciprocal rank fusion: what ranks well in either list comes first."""

    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1 / (RRF_K + rank + 1)

    return sorted(scores, key=lambda chunk_id: scores[chunk_id], reverse=True)


async def search(query: str, scope: Scope, *, limit: int) -> tuple[list, str]:
    """The best chunks for ``query``, at most ``PER_CONVERSATION`` from any one
    conversation, and how they were found ("keyword" or "keyword+vector")."""

    keyword = await _keyword(query, scope)
    vector = await _vector(query, scope)
    ranked = fuse(keyword, vector)
    rows = {
        str(chunk.id): chunk
        async for chunk in _allowed(scope)
        .filter(id__in=ranked)
        .select_related("interaction__customer", "interaction__queue")
    }

    kept = []
    per_conversation: dict = {}
    for chunk_id in ranked:
        chunk = rows.get(chunk_id)  # gone or not allowed: dropped
        if chunk is None:
            continue

        seen = per_conversation.get(chunk.interaction_id, 0)
        if seen >= PER_CONVERSATION:
            continue

        per_conversation[chunk.interaction_id] = seen + 1
        kept.append(chunk)

        if len(kept) >= limit:
            break

    return kept, "keyword+vector" if vector else "keyword"
