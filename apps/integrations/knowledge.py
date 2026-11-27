"""Tenant-scoped approved-knowledge provider backed by Milvus.

The knowledge base is the only source the voicebot may treat as authoritative
for policy/product answers. Retrieval is always scoped to the caller's
organisation: a single Milvus collection stores rows tagged with
``organisation_id`` and every query filters on it, so one tenant can never
retrieve another tenant's documents.

Configuration (all optional): when ``MILVUS_URI`` or the embedding endpoint is
not configured, this returns the empty provider and the voicebot simply has no
approved content rather than falling back to the model's own knowledge.
"""

import logging

import httpx
from asgiref.sync import sync_to_async
from django.conf import settings

from apps.common.db import release_db_connection
from apps.voice_agents.providers import (
    EmptyKnowledgeProvider,
    KnowledgeMatch,
    KnowledgeProvider,
)

logger = logging.getLogger(__name__)

_DEFAULT_COLLECTION = "kora_knowledge"
_DEFAULT_DIM = 1536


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
    uri = getattr(settings, "MILVUS_URI", "") or ""
    embedding_base = getattr(settings, "EMBEDDING_BASE_URL", "") or ""
    if not uri or not embedding_base:
        return False
    try:
        import pymilvus  # noqa: F401
    except ImportError:
        return False
    return True


def knowledge_status() -> dict:
    configured = knowledge_search_configured()
    collection = getattr(settings, "MILVUS_KNOWLEDGE_COLLECTION", _DEFAULT_COLLECTION)
    if configured:
        message = "Approved knowledge search is configured."
    else:
        message = (
            "Knowledge search is not configured. Documents can still be saved, "
            "but agents will not retrieve them until Milvus and embeddings are set."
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


class MilvusKnowledgeStore:
    """Low-level Milvus helpers shared by search and ingest."""

    def __init__(self, *, uri: str, token: str, collection: str) -> None:
        self._uri = uri
        self._token = token
        self._collection = collection

    def _client(self):
        from pymilvus import MilvusClient

        return MilvusClient(uri=self._uri, token=self._token)

    def ensure_collection(self, *, dim: int = _DEFAULT_DIM) -> None:
        from pymilvus import DataType

        client = self._client()
        if client.has_collection(self._collection):
            return
        schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=128)
        schema.add_field("organisation_id", DataType.VARCHAR, max_length=64)
        schema.add_field("source_id", DataType.VARCHAR, max_length=64)
        schema.add_field("document_id", DataType.VARCHAR, max_length=64)
        schema.add_field("title", DataType.VARCHAR, max_length=512)
        schema.add_field("snippet", DataType.VARCHAR, max_length=4000)
        schema.add_field("embedding", DataType.FLOAT_VECTOR, dim=dim)
        index_params = client.prepare_index_params()
        index_params.add_index(
            field_name="embedding",
            index_type="AUTOINDEX",
            metric_type="COSINE",
        )
        client.create_collection(
            collection_name=self._collection,
            schema=schema,
            index_params=index_params,
        )

    def upsert_chunks(self, rows: list[dict]) -> None:
        if not rows:
            return
        client = self._client()
        dim = len(rows[0]["embedding"])
        self.ensure_collection(dim=dim)
        client.upsert(collection_name=self._collection, data=rows)

    def delete_document(self, *, organisation_id, document_id: str) -> None:
        client = self._client()
        if not client.has_collection(self._collection):
            return
        client.delete(
            collection_name=self._collection,
            filter=(
                f'organisation_id == "{organisation_id}" and '
                f'document_id == "{document_id}"'
            ),
        )

    def delete_source(self, *, organisation_id, source_id: str) -> None:
        client = self._client()
        if not client.has_collection(self._collection):
            return
        client.delete(
            collection_name=self._collection,
            filter=(
                f'organisation_id == "{organisation_id}" and source_id == "{source_id}"'
            ),
        )

    def search(
        self,
        *,
        vector: list[float],
        organisation_id,
        limit: int,
        source_ids: list[str] | None = None,
    ):
        client = self._client()
        if not client.has_collection(self._collection):
            return []
        clauses = [f'organisation_id == "{organisation_id}"']
        if source_ids:
            quoted = ", ".join(f'"{sid}"' for sid in source_ids)
            clauses.append(f"source_id in [{quoted}]")
        return client.search(
            collection_name=self._collection,
            data=[vector],
            limit=limit,
            filter=" and ".join(clauses),
            output_fields=["document_id", "source_id", "title", "snippet"],
        )


def build_milvus_store() -> MilvusKnowledgeStore | None:
    if not knowledge_search_configured():
        return None
    return MilvusKnowledgeStore(
        uri=getattr(settings, "MILVUS_URI", "") or "",
        token=getattr(settings, "MILVUS_TOKEN", "") or "",
        collection=getattr(
            settings, "MILVUS_KNOWLEDGE_COLLECTION", _DEFAULT_COLLECTION
        ),
    )


class MilvusKnowledgeProvider:
    """Searches an organisation-scoped collection in Milvus."""

    def __init__(
        self,
        *,
        store: MilvusKnowledgeStore,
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
            results = await sync_to_async(self._store.search, thread_sensitive=False)(
                vector=vector,
                organisation_id=organisation.id,
                limit=limit,
                source_ids=ids or None,
            )
        except Exception:  # noqa: BLE001 - pymilvus raises many types
            logger.exception("Milvus knowledge search failed.")
            return []

        matches: list[KnowledgeMatch] = []
        for hit_group in results or []:
            for hit in hit_group:
                entity = hit.get("entity", {}) if isinstance(hit, dict) else {}
                source_id = str(entity.get("source_id", "") or "") or None
                matches.append(
                    KnowledgeMatch(
                        document_id=str(entity.get("document_id", "")),
                        title=str(entity.get("title", "")),
                        snippet=str(entity.get("snippet", "")),
                        source_id=source_id,
                    )
                )
        return matches


def build_knowledge_provider() -> KnowledgeProvider:
    store = build_milvus_store()
    embeder = build_embedding_client()
    if store is None or embeder is None:
        return EmptyKnowledgeProvider()
    return MilvusKnowledgeProvider(store=store, embeder=embeder)
