"""Tenant-scoped approved-knowledge provider backed by a vector store.

The knowledge base is the only source the voicebot may treat as authoritative
for policy/product answers. Retrieval is always scoped to the caller's
organisation: a single collection stores rows tagged with
``organisation_id`` and every query filters on it, so one tenant can never
retrieve another tenant's documents.

Configuration (all optional): when the vector store (``VECTOR_STORE``, see
apps/integrations/vector_store) or the embedding endpoint is not configured,
this returns the empty provider and the voicebot simply has no approved
content rather than falling back to the model's own knowledge.
"""

import logging

import httpx
from asgiref.sync import sync_to_async
from django.conf import settings

from apps.common.db import release_db_connection
from apps.integrations.vector_store import (
    VectorStore,
    build_vector_store,
    vector_store_configured,
)
from apps.voice_agents.providers import (
    EmptyKnowledgeProvider,
    KnowledgeMatch,
    KnowledgeProvider,
)

logger = logging.getLogger(__name__)


class EmbeddingClient:
    """Minimal OpenAI-compatible embeddings client."""

    def __init__(self, *, base_url: str, api_key: str, model: str, timeout: float):
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._timeout = timeout

    async def embed(self, text: str) -> list[float]:
        headers = {"Content-Type": "application/json"}

        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        await release_db_connection()

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            response = await client.post(
                f"{self._base_url}/embeddings",
                headers=headers,
                json={"model": self._model, "input": text},
            )

        response.raise_for_status()
        data = response.json()

        return list(data["data"][0]["embedding"])

    async def embed_many(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []

        headers = {"Content-Type": "application/json"}

        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        await release_db_connection()

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            response = await client.post(
                f"{self._base_url}/embeddings",
                headers=headers,
                json={"model": self._model, "input": texts},
            )

        response.raise_for_status()
        data = response.json()
        rows = sorted(data["data"], key=lambda item: item["index"])

        return [list(row["embedding"]) for row in rows]


def knowledge_search_configured() -> bool:
    return bool(settings.EMBEDDING_BASE_URL) and vector_store_configured()


def knowledge_status() -> dict:
    configured = knowledge_search_configured()
    collection = settings.MILVUS_KNOWLEDGE_COLLECTION

    if configured:
        message = "Approved knowledge search is configured."
    else:
        message = (
            "Knowledge search is not configured. Documents can still be saved, "
            "but agents will not retrieve them until a vector store and embeddings "
            "are set."
        )

    return {
        "configured": configured,
        "collection": collection,
        "message": message,
    }


def build_embedding_client() -> EmbeddingClient | None:
    embedding_base = getattr(settings, "EMBEDDING_BASE_URL", "") or ""
    if not embedding_base:
        return None

    return EmbeddingClient(
        base_url=embedding_base,
        api_key=getattr(settings, "EMBEDDING_API_KEY", "") or "",
        model=getattr(settings, "EMBEDDING_MODEL", "text-embedding-3-small"),
        timeout=float(getattr(settings, "EMBEDDING_TIMEOUT", 5.0)),
    )


class VectorKnowledgeProvider:
    """Searches the organisation's chunks in the configured vector store."""

    def __init__(
        self,
        *,
        store: VectorStore,
        embeder: EmbeddingClient,
    ) -> None:
        self._store = store
        self._embeder = embeder

    async def search(
        self,
        *,
        organisation,
        query: str,
        limit: int = 3,
        source_ids: list | None = None,
    ) -> list[KnowledgeMatch]:
        """Find knowledge passages close in meaning to the question.

        A failure returns no matches instead of an error, so the agent can say it does
        not know rather than the call breaking.
        """

        if not query.strip():
            return []

        try:
            vector = await self._embeder.embed(query)
        except httpx.HTTPError, KeyError, ValueError:
            logger.warning("Knowledge embedding failed; returning no matches.")
            return []

        ids = [str(sid) for sid in (source_ids or []) if sid]

        try:
            await release_db_connection()
            hits = await sync_to_async(self._store.search, thread_sensitive=False)(
                vector=vector,
                organisation_id=organisation.id,
                limit=limit,
                source_ids=ids or None,
            )
        except Exception:  # noqa: BLE001 - vector store clients raise many types
            logger.exception("Knowledge vector search failed.")
            return []

        return [
            KnowledgeMatch(
                document_id=hit.document_id,
                title=hit.title,
                snippet=hit.snippet,
                source_id=hit.source_id or None,
            )
            for hit in hits
        ]


def build_knowledge_provider() -> KnowledgeProvider:
    if not knowledge_search_configured():
        return EmptyKnowledgeProvider()

    store = build_vector_store()
    embeder = build_embedding_client()
    if store is None or embeder is None:
        return EmptyKnowledgeProvider()

    return VectorKnowledgeProvider(store=store, embeder=embeder)
