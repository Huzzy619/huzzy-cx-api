from __future__ import annotations

from apps.common.base_repository import BaseRepository
from apps.workforce.models import AgentProfile, Team


class AgentProfileRepository(BaseRepository[AgentProfile]):
    model = AgentProfile


class TeamRepository(BaseRepository[Team]):
    model = Team


agent_profile_repository = AgentProfileRepository()
team_repository = TeamRepository()
