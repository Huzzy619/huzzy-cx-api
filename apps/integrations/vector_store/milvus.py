"""Milvus (self-hosted or Zilliz Cloud) as the knowledge vector store."""

from django.conf import settings

from apps.integrations.vector_store.base import VectorHit


def milvus_configured() -> bool:
    if not settings.MILVUS_URI:
        return False
    try:
        import pymilvus  # noqa: F401
    except ImportError:
        return False
    return True


class MilvusVectorStore:
    def __init__(self, *, uri: str, token: str, collection: str) -> None:
        self._uri = uri
        self._token = token
        self._collection = collection

    @classmethod
    def from_settings(cls) -> MilvusVectorStore:
        return cls(
            uri=settings.MILVUS_URI,
            token=settings.MILVUS_TOKEN,
            collection=settings.MILVUS_KNOWLEDGE_COLLECTION,
        )

    def _client(self):
        from pymilvus import MilvusClient

        return MilvusClient(uri=self._uri, token=self._token)

    def ensure_collection(self, *, dim: int) -> None:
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
        self.ensure_collection(dim=len(rows[0]["embedding"]))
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
    ) -> list[VectorHit]:
        client = self._client()
        if not client.has_collection(self._collection):
            return []
        clauses = [f'organisation_id == "{organisation_id}"']
        if source_ids:
            quoted = ", ".join(f'"{sid}"' for sid in source_ids)
            clauses.append(f"source_id in [{quoted}]")
        results = client.search(
            collection_name=self._collection,
            data=[vector],
            limit=limit,
            filter=" and ".join(clauses),
            output_fields=["document_id", "source_id", "title", "snippet"],
        )
        hits: list[VectorHit] = []
        for hit_group in results or []:
            for hit in hit_group:
                entity = hit.get("entity", {}) if isinstance(hit, dict) else {}
                hits.append(
                    VectorHit(
                        document_id=str(entity.get("document_id", "")),
                        source_id=str(entity.get("source_id", "") or ""),
                        title=str(entity.get("title", "")),
                        snippet=str(entity.get("snippet", "")),
                    )
                )
        return hits
