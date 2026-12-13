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
