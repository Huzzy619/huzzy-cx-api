from apps.activation.models import AgentTemplate
from apps.common.base_repository import BaseRepository


class AgentTemplateRepository(BaseRepository[AgentTemplate]):
    model = AgentTemplate

    async def published(self) -> list[AgentTemplate]:
        """In gallery order, with their starter tests loaded."""

        rows = self.filter(status=AgentTemplate.Status.PUBLISHED)
        return [row async for row in rows.prefetch_related("tests")]


agent_template_repository = AgentTemplateRepository()

__all__ = ["agent_template_repository"]
