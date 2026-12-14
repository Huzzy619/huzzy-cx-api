"""Organisation-scoped knowledge source and document reads."""

from django.db.models import Count, Q

from apps.common.base_repository import BaseRepository
from apps.integrations.models import KnowledgeDocument, KnowledgeSource


class KnowledgeSourceRepository(BaseRepository[KnowledgeSource]):
    model = KnowledgeSource

    def _with_counts(self, **filters):
        """Annotates ``document_count`` and ``indexed_count``."""

        return self.filter(**filters).annotate(
            document_count=Count("documents"),
            indexed_count=Count(
                "documents",
                filter=Q(documents__status=KnowledgeDocument.Status.INDEXED),
            ),
        )

    async def with_counts_for_organisation(
        self, organisation_id
    ) -> list[KnowledgeSource]:
        qs = self._with_counts(organisation_id=organisation_id).order_by("name")
        return [source async for source in qs]

    async def with_counts_in_organisation(
        self, *, organisation_id, source_id
    ) -> KnowledgeSource | None:
        return await self._with_counts(
            pk=source_id, organisation_id=organisation_id
        ).afirst()

    async def exists_in_organisation(self, *, organisation_id, source_id) -> bool:
        return await self.filter(
            pk=source_id, organisation_id=organisation_id
        ).aexists()


class KnowledgeDocumentRepository(BaseRepository[KnowledgeDocument]):
    model = KnowledgeDocument

    async def for_source(
        self, *, organisation_id, source_id
    ) -> list[KnowledgeDocument]:
        qs = self.filter(organisation_id=organisation_id, source_id=source_id)
        return [doc async for doc in qs.order_by("-created_at", "-id")]

    async def counts_for_source(self, source: KnowledgeSource) -> tuple[int, int]:
        """``(document_count, indexed_count)`` for one source."""

        document_count = await source.documents.acount()
        indexed_count = await source.documents.filter(
            status=KnowledgeDocument.Status.INDEXED
        ).acount()
        return document_count, indexed_count


knowledge_source_repository = KnowledgeSourceRepository()
knowledge_document_repository = KnowledgeDocumentRepository()
