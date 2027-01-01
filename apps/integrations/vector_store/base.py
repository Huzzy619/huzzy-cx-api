"""What the knowledge base needs from a vector database.

Every row and every query is scoped by ``organisation_id``; an implementation
must filter on it so one tenant can never read another tenant's chunks.
"""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class VectorHit:
    document_id: str
    source_id: str
    title: str
    snippet: str


class VectorStore(Protocol):
    def upsert_chunks(self, rows: list[dict]) -> None:
        """Write chunks. Each row has ``id``, ``organisation_id``, ``source_id``,
        ``document_id``, ``title``, ``snippet`` and ``embedding``. Creates the
        collection on first write, sized to the embedding."""

        ...

    def delete_document(self, *, organisation_id, document_id: str) -> None: ...

    def delete_source(self, *, organisation_id, source_id: str) -> None: ...

    def search(
        self,
        *,
        vector: list[float],
        organisation_id,
        limit: int,
        source_ids: list[str] | None = None,
    ) -> list[VectorHit]: ...


@dataclass(frozen=True)
class ChunkFilter:
    """What a conversation search may return. ``organisation_id`` is required
    and always applied; the rest narrow it further."""

    organisation_id: str
    kinds: tuple[str, ...]
    started_from: int  # epoch seconds, inclusive
    started_to: int  # epoch seconds, exclusive
    include_simulation: bool = False
    channel: str | None = None
    # Agents: only conversations this membership handled (ASK-SEC-01).
    handled_by: str | None = None


class ChunkIndex(Protocol):
    """Vectors of conversation chunks (ASK-CI-30). Each row has ``id`` (the
    chunk id), ``organisation_id``, ``interaction_id``, ``kind``, ``channel``,
    ``started_at`` (epoch seconds), ``is_simulation``, ``handled_by`` (a list
    of membership ids) and ``embedding``."""

    def upsert(self, rows: list[dict]) -> None: ...

    def delete_interaction(
        self, *, organisation_id: str, interaction_id: str, kinds: tuple[str, ...]
    ) -> None: ...

    def search(
        self, *, vector: list[float], where: ChunkFilter, limit: int
    ) -> list[str]:
        """Chunk ids, best match first."""

        ...
