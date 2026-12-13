"""VECTOR_STORE picks the backend; search sees backend-neutral hits."""

import asyncio
from types import SimpleNamespace

import pytest

from apps.integrations.knowledge import VectorKnowledgeProvider
from apps.integrations.vector_store import build_vector_store, vector_store_configured
from apps.integrations.vector_store.base import VectorHit
from apps.integrations.vector_store.milvus import MilvusVectorStore

pytestmark = pytest.mark.unit


def test_milvus_selected_when_uri_set(settings):
    settings.VECTOR_STORE = "milvus"
    settings.MILVUS_URI = "http://milvus:19530"
    assert vector_store_configured() is True
    assert isinstance(build_vector_store(), MilvusVectorStore)


def test_unconfigured_store_builds_nothing(settings):
    settings.VECTOR_STORE = "milvus"
    settings.MILVUS_URI = ""
    assert build_vector_store() is None


def test_unknown_store_is_an_error(settings):
    settings.VECTOR_STORE = "nope"
    with pytest.raises(ValueError, match="Unknown vector store"):
        vector_store_configured()


class _Store:
    def search(self, *, vector, organisation_id, limit, source_ids=None):
        assert organisation_id == "org-1"
        return [VectorHit(document_id="d1", source_id="", title="T", snippet="S")]


class _Embedder:
    async def embed(self, text):
        return [0.1, 0.2]


def test_provider_maps_hits_to_matches():
    provider = VectorKnowledgeProvider(store=_Store(), embeder=_Embedder())
    matches = asyncio.run(
        provider.search(organisation=SimpleNamespace(id="org-1"), query="refunds")
    )
    assert [(m.document_id, m.source_id, m.snippet) for m in matches] == [
        ("d1", None, "S")
    ]
