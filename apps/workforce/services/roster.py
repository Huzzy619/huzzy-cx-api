"""Read-only views of the team: rosters, finding people, presence today, skills.

Used by Ask Kora's workforce tools; pages can adopt them as they need them.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from apps.common.base_service import BaseService
from apps.workforce.models import AgentActivity, AgentProfile, AgentSkill, Team
from apps.workforce.repositories import (
    agent_activity_repository,
    agent_profile_repository,
    agent_skill_repository,
    team_repository,
)


class ListTeamsWithCountsService(BaseService):
    def __init__(self, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> list[Team]:
        return await team_repository.with_member_counts(self.organisation_id)


class TeamRosterService(BaseService):
    def __init__(self, organisation_id, team_id: UUID):
        self.organisation_id = organisation_id
        self.team_id = team_id

    async def process(self, *args: Any, **kwargs: Any) -> list[AgentProfile]:
        return await agent_profile_repository.in_team(
            organisation_id=self.organisation_id, team_id=self.team_id
        )


class FindAgentsService(BaseService):
    def __init__(self, organisation_id, name: str):
        self.organisation_id = organisation_id
        self.name = name

    async def process(self, *args: Any, **kwargs: Any) -> list[AgentProfile]:
        if not self.name.strip():
            return []
        return await agent_profile_repository.named(
            organisation_id=self.organisation_id, name=self.name
        )


class AgentActivitySinceService(BaseService):
    """Presence spells overlapping ``since``, oldest first."""

    def __init__(self, organisation_id, agent_id: UUID, since: datetime):
        self.organisation_id = organisation_id
        self.agent_id = agent_id
        self.since = since

    async def process(self, *args: Any, **kwargs: Any) -> list[AgentActivity]:
        return await agent_activity_repository.overlapping(
            organisation_id=self.organisation_id,
            agent_id=self.agent_id,
            since=self.since,
        )


class ListSkillsService(BaseService):
    def __init__(self, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> list[AgentSkill]:
        return await agent_skill_repository.with_agent_counts(self.organisation_id)


class MyAgentProfileService(BaseService):
    """The caller's own agent profile, with name and team, or None."""

    def __init__(self, organisation_id, user_id):
        self.organisation_id = organisation_id
        self.user_id = user_id

    async def process(self, *args: Any, **kwargs: Any) -> AgentProfile | None:
        if not self.user_id:
            return None

        profile = await agent_profile_repository.afor_principal(
            organisation_id=self.organisation_id, user_id=self.user_id
        )
        if profile is None:
            return None

        return await agent_profile_repository.in_organisation(
            organisation_id=self.organisation_id, profile_id=profile.id
        )
