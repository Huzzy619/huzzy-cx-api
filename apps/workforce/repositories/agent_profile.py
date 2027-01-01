"""Database access for agent profiles and teams."""

from django.db.models import Count

from apps.common.base_repository import BaseRepository
from apps.workforce.models import AgentProfile, Team


class AgentProfileRepository(BaseRepository[AgentProfile]):
    model = AgentProfile

    async def for_organisation(self, organisation_id) -> list[AgentProfile]:
        qs = (
            self.filter(organisation_id=organisation_id)
            .select_related("membership__user")
            .order_by("-created_at")
        )
        return [profile async for profile in qs]

    async def active_for_organisation(self, organisation_id) -> list[AgentProfile]:
        qs = self.filter(
            organisation_id=organisation_id, status=AgentProfile.Status.ACTIVE
        )
        return [profile async for profile in qs]

    async def in_organisation(
        self, *, organisation_id, profile_id
    ) -> AgentProfile | None:
        return await self.afilter_first(
            related_objects=["membership__user", "team"],
            organisation_id=organisation_id,
            id=profile_id,
        )

    def for_principal(self, *, organisation_id, user_id) -> AgentProfile | None:
        return self.filter(
            organisation_id=organisation_id,
            membership__user_id=user_id,
        ).first()

    async def afor_principal(self, *, organisation_id, user_id) -> AgentProfile | None:
        return await self.afilter_first(
            organisation_id=organisation_id,
            membership__user_id=user_id,
        )

    async def in_team(self, *, organisation_id, team_id) -> list[AgentProfile]:
        qs = (
            self.filter(organisation_id=organisation_id, team_id=team_id)
            .select_related("membership__user", "team")
            .order_by("membership__user__full_name")
        )
        return [profile async for profile in qs]

    async def named(self, *, organisation_id, name: str) -> list[AgentProfile]:
        """Agents whose name contains ``name``, best match first."""

        qs = (
            self.filter(
                organisation_id=organisation_id,
                membership__user__full_name__icontains=name.strip()[:100],
            )
            .select_related("membership__user", "team")
            .order_by("membership__user__full_name")
        )
        return [profile async for profile in qs[:10]]


class TeamRepository(BaseRepository[Team]):
    model = Team

    async def for_organisation(self, organisation_id) -> list[Team]:
        qs = self.filter(organisation_id=organisation_id).order_by("name")
        return [team async for team in qs]

    async def with_member_counts(self, organisation_id) -> list[Team]:
        qs = (
            self.filter(organisation_id=organisation_id)
            .select_related("lead")
            .annotate(members=Count("agents"))
            .order_by("name")
        )
        return [team async for team in qs]

    async def in_organisation(self, *, organisation, team_id) -> Team | None:
        return await self.afilter_first(organisation=organisation, id=team_id)


agent_profile_repository = AgentProfileRepository()
team_repository = TeamRepository()
