"""Knowledge catalog reads (sources with document counts, documents)."""

from typing import Any
from uuid import UUID

from ninja.errors import HttpError

from apps.common.base_service import BaseService
from apps.integrations.cache import knowledge_sources_cache
from apps.integrations.repositories import (
    knowledge_document_repository,
    knowledge_source_repository,
)
from apps.integrations.schemas import KnowledgeSourceRead
from apps.integrations.services.knowledge import ingest as knowledge_ingest
from apps.integrations.utils import knowledge_source_read


class ListKnowledgeSourcesService(BaseService):
    def __init__(self, *, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> list[KnowledgeSourceRead]:
        org_id = self.organisation_id

        async def build() -> list[KnowledgeSourceRead]:
            sources = await knowledge_source_repository.with_counts_for_organisation(
                org_id
            )
            return [
                knowledge_source_read(
                    source,
                    document_count=source.document_count,
                    indexed_count=source.indexed_count,
                )
                for source in sources
            ]

        return await knowledge_sources_cache.aget_or_build(build, scope_id=org_id)


class GetKnowledgeSourceService(BaseService):
    def __init__(self, *, organisation_id, source_id: UUID):
        self.organisation_id = organisation_id
        self.source_id = source_id

    async def process(self, *args: Any, **kwargs: Any) -> KnowledgeSourceRead:
        source = await knowledge_source_repository.with_counts_in_organisation(
            organisation_id=self.organisation_id, source_id=self.source_id
        )
        if source is None:
            raise HttpError(404, "Knowledge source not found.")

        return knowledge_source_read(
            source,
            document_count=source.document_count,
            indexed_count=source.indexed_count,
        )


class UpdateKnowledgeSourceService(BaseService):
    def __init__(
        self,
        *,
        organisation_id,
        source_id: UUID,
        name: str | None,
        description: str | None,
    ):
        self.organisation_id = organisation_id
        self.source_id = source_id
        self.name = name
        self.description = description

    async def process(self, *args: Any, **kwargs: Any) -> KnowledgeSourceRead:
        source = await knowledge_ingest.update_source(
            organisation_id=self.organisation_id,
            source_id=self.source_id,
            name=self.name,
            description=self.description,
        )

        (
            document_count,
            indexed_count,
        ) = await knowledge_document_repository.counts_for_source(source)
        return knowledge_source_read(
            source, document_count=document_count, indexed_count=indexed_count
        )


class ListKnowledgeDocumentsService(BaseService):
    def __init__(self, *, organisation_id, source_id: UUID):
        self.organisation_id = organisation_id
        self.source_id = source_id

    async def process(self, *args: Any, **kwargs: Any):
        if not await knowledge_source_repository.exists_in_organisation(
            organisation_id=self.organisation_id, source_id=self.source_id
        ):
            raise HttpError(404, "Knowledge source not found.")
        return await knowledge_document_repository.for_source(
            organisation_id=self.organisation_id, source_id=self.source_id
        )
