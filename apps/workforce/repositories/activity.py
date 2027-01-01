"""Database access for agents' states over time and their skills."""

from django.db.models import Count, Q

from apps.common.base_repository import BaseRepository
from apps.workforce.models import AgentActivity, AgentSkill


class AgentActivityRepository(BaseRepository[AgentActivity]):
    model = AgentActivity

    async def overlapping(
        self, *, organisation_id, agent_id, since
    ) -> list[AgentActivity]:
        """Presence spells still open at ``since`` or begun after it, oldest first."""

        qs = self.filter(
            Q(ended_at__isnull=True) | Q(ended_at__gt=since),
            organisation_id=organisation_id,
            agent_id=agent_id,
        ).order_by("started_at")
        return [row async for row in qs]


class AgentSkillRepository(BaseRepository[AgentSkill]):
    model = AgentSkill

    async def with_agent_counts(self, organisation_id) -> list[AgentSkill]:
        qs = (
            self.filter(organisation_id=organisation_id)
            .annotate(agents=Count("assignments"))
            .order_by("name")
        )
        return [skill async for skill in qs]


agent_activity_repository = AgentActivityRepository()
agent_skill_repository = AgentSkillRepository()
