from __future__ import annotations

from apps.common.base_repository import BaseRepository
from apps.workforce.models import AgentProfile, Team


class AgentProfileRepository(BaseRepository[AgentProfile]):
    model = AgentProfile

    def for_organisation(self, organisation_id) -> list[AgentProfile]:
        return list(
            self.filter(organisation_id=organisation_id).order_by("-created_at")
        )

    def in_organisation(self, *, organisation_id, profile_id) -> AgentProfile | None:
        return self.filter_first(organisation_id=organisation_id, id=profile_id)

    def for_principal(self, *, organisation_id, user_id) -> AgentProfile | None:
        return self.filter(
            organisation_id=organisation_id,
            membership__user_id=user_id,
        ).first()


class TeamRepository(BaseRepository[Team]):
    model = Team

    def for_organisation(self, organisation_id) -> list[Team]:
        return list(self.filter(organisation_id=organisation_id).order_by("name"))

    def in_organisation(self, *, organisation, team_id) -> Team | None:
        return self.filter_first(organisation=organisation, id=team_id)


agent_profile_repository = AgentProfileRepository()
team_repository = TeamRepository()
