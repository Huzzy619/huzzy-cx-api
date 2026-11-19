"""Organisation-scoped integration source and tool reads."""

from apps.common.base_repository import BaseRepository
from apps.integrations.models import IntegrationSource, ToolDefinition


class IntegrationSourceRepository(BaseRepository[IntegrationSource]):
    model = IntegrationSource

    async def for_organisation(self, organisation_id) -> list[IntegrationSource]:
        qs = self.filter(organisation_id=organisation_id)
        return [source async for source in qs.order_by("name")]

    async def in_organisation(
        self, *, organisation_id, source_id
    ) -> IntegrationSource | None:
        return await self.afilter_first(organisation_id=organisation_id, id=source_id)


class ToolDefinitionRepository(BaseRepository[ToolDefinition]):
    model = ToolDefinition

    async def for_source(self, source: IntegrationSource) -> list[ToolDefinition]:
        qs = self.filter(source=source)
        return [tool async for tool in qs.order_by("name")]


integration_source_repository = IntegrationSourceRepository()
tool_definition_repository = ToolDefinitionRepository()
