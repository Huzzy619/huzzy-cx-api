"""The knowledge vector store ``VECTOR_STORE`` selects.

A new backend (pgvector, Qdrant, Pinecone, ...) implements ``VectorStore`` and
is added to ``_STORES`` with its "is it configured" check.
"""

from collections.abc import Callable

from django.conf import settings

from apps.integrations.vector_store.base import VectorHit, VectorStore
from apps.integrations.vector_store.milvus import MilvusVectorStore, milvus_configured

__all__ = ["VectorHit", "VectorStore", "build_vector_store", "vector_store_configured"]

# name -> (is configured?, build)
_STORES: dict[str, tuple[Callable[[], bool], Callable[[], VectorStore]]] = {
    "milvus": (milvus_configured, MilvusVectorStore.from_settings),
}


def _selected() -> tuple[Callable[[], bool], Callable[[], VectorStore]]:
    name = settings.VECTOR_STORE.strip().lower()
    try:
        return _STORES[name]
    except KeyError as exc:
        raise ValueError(f"Unknown vector store: {name}") from exc


def vector_store_configured() -> bool:
    configured, _ = _selected()
    return configured()


def build_vector_store() -> VectorStore | None:
    configured, build = _selected()
    return build() if configured() else None
