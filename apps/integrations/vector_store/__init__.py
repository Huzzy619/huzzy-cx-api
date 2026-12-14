"""The vector store ``VECTOR_STORE`` selects, for knowledge and conversations.

A new backend (pgvector, Qdrant, Pinecone, ...) implements ``VectorStore`` and
``ChunkIndex`` and is added to ``_STORES`` with its "is it configured" check.
"""

from collections.abc import Callable

from django.conf import settings

from apps.integrations.vector_store.base import (
    ChunkFilter,
    ChunkIndex,
    VectorHit,
    VectorStore,
)
from apps.integrations.vector_store.milvus import (
    MilvusChunkIndex,
    MilvusVectorStore,
    milvus_configured,
)

__all__ = [
    "ChunkFilter",
    "ChunkIndex",
    "VectorHit",
    "VectorStore",
    "build_chunk_index",
    "build_vector_store",
    "vector_store_configured",
]

# name -> (is configured?, knowledge store, conversation chunk index)
_STORES: dict[
    str,
    tuple[Callable[[], bool], Callable[[], VectorStore], Callable[[], ChunkIndex]],
] = {
    "milvus": (
        milvus_configured,
        MilvusVectorStore.from_settings,
        MilvusChunkIndex.from_settings,
    ),
}


def _selected():
    name = settings.VECTOR_STORE.strip().lower()
    try:
        return _STORES[name]
    except KeyError as exc:
        raise ValueError(f"Unknown vector store: {name}") from exc


def vector_store_configured() -> bool:
    configured, _, _ = _selected()
    return configured()


def build_vector_store() -> VectorStore | None:
    configured, build, _ = _selected()
    return build() if configured() else None


def build_chunk_index() -> ChunkIndex | None:
    configured, _, build = _selected()
    return build() if configured() else None
