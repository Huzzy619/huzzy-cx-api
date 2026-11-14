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

from __future__ import annotations

import logging

import httpx
from asgiref.sync import sync_to_async
from django.conf import settings

from apps.voice_agents.providers import (
    EmptyKnowledgeProvider,
    KnowledgeMatch,
    KnowledgeProvider,
)

logger = logging.getLogger(__name__)

_DEFAULT_COLLECTION = "kora_knowledge"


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
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            response = await client.post(
                f"{self._base_url}/embeddings",
                headers=headers,
                json={"model": self._model, "input": text},
            )
        response.raise_for_status()
        data = response.json()
        return list(data["data"][0]["embedding"])


class MilvusKnowledgeProvider:
    """Searches an organisation-scoped collection in Milvus."""

    def __init__(
        self,
        *,
        uri: str,
        token: str,
        collection: str,
        embeder: EmbeddingClient,
    ) -> None:
        self._uri = uri
        self._token = token
        self._collection = collection
        self._embeder = embeder

    def _search(self, *, vector: list[float], organisation_id, limit: int):
        from pymilvus import MilvusClient

        client = MilvusClient(uri=self._uri, token=self._token or None)
        return client.search(
            collection_name=self._collection,
            data=[vector],
            limit=limit,
            filter=f'organisation_id == "{organisation_id}"',
            output_fields=["document_id", "title", "snippet"],
        )

    async def search(
        self, *, organisation, query: str, limit: int = 3
    ) -> list[KnowledgeMatch]:
        if not query.strip():
            return []
        try:
            vector = await self._embeder.embed(query)
        except httpx.HTTPError, KeyError, ValueError:
            logger.warning("Knowledge embedding failed; returning no matches.")
            return []

        try:
            # pymilvus is a blocking gRPC client; keep it off the event loop.
            results = await sync_to_async(self._search, thread_sensitive=False)(
                vector=vector, organisation_id=organisation.id, limit=limit
            )
        except Exception:  # noqa: BLE001 - pymilvus raises many types
            logger.exception("Milvus knowledge search failed.")
            return []

        matches: list[KnowledgeMatch] = []
        for hit_group in results or []:
            for hit in hit_group:
                entity = hit.get("entity", {}) if isinstance(hit, dict) else {}
                matches.append(
                    KnowledgeMatch(
                        document_id=str(entity.get("document_id", "")),
                        title=str(entity.get("title", "")),
                        snippet=str(entity.get("snippet", "")),
                    )
                )
        return matches


def build_knowledge_provider() -> KnowledgeProvider:
    uri = getattr(settings, "MILVUS_URI", "") or ""
    embedding_base = getattr(settings, "EMBEDDING_BASE_URL", "") or ""
    if not uri or not embedding_base:
        return EmptyKnowledgeProvider()

    try:
        import pymilvus  # noqa: F401
    except ImportError:
        logger.warning(
            "MILVUS_URI is configured but pymilvus is not installed; "
            "knowledge retrieval is disabled."
        )
        return EmptyKnowledgeProvider()

    embeder = EmbeddingClient(
        base_url=embedding_base,
        api_key=getattr(settings, "EMBEDDING_API_KEY", "") or "",
        model=getattr(settings, "EMBEDDING_MODEL", "text-embedding-3-small"),
        timeout=float(getattr(settings, "EMBEDDING_TIMEOUT", 5.0)),
    )
    return MilvusKnowledgeProvider(
        uri=uri,
        token=getattr(settings, "MILVUS_TOKEN", "") or "",
        collection=getattr(
            settings, "MILVUS_KNOWLEDGE_COLLECTION", _DEFAULT_COLLECTION
        ),
        embeder=embeder,
    )
