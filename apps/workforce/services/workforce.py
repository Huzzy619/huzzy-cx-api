"""Escalation teams and agent profiles."""

from typing import Any
from uuid import UUID

from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError
from django.http import Http404

from apps.common.base_service import BaseService
from apps.common.exceptions import ValidationError
from apps.common.tenancy import assert_same_organisation
from apps.identity.models import OrganisationMembership
from apps.identity.repositories import membership_repository
from apps.organisations.repositories import organisation_repository
from apps.workforce.models import AgentProfile, Team
from apps.workforce.repositories import agent_profile_repository, team_repository


async def _organisation(organisation_id):
    try:
        return await organisation_repository.aget(pk=organisation_id)
    except ObjectDoesNotExist as exc:
        raise Http404 from exc


def create_agent_profile(
    *,
    organisation,
    membership: OrganisationMembership,
    team: Team | None,
    max_concurrent_voice: int,
) -> AgentProfile:
    """Sync helper for nesting inside another ``@atomic_core`` (invite accept)."""

    if membership.role != OrganisationMembership.Role.AGENT:
        raise ValidationError(
            "Escalation profiles can only be created for the agent role."
        )

    assert_same_organisation(
        organisation=organisation,
        objects=[("membership", membership), ("team", team)],
    )

    try:
        return agent_profile_repository.create(
            organisation=organisation,
            membership=membership,
            team=team,
            preferred_delivery=AgentProfile.DeliveryChannel.WEBRTC,
            max_concurrent_voice=max_concurrent_voice,
        )
    except IntegrityError as exc:
        raise ValidationError("This member already has an escalation profile.") from exc


class ListTeamsService(BaseService):
    def __init__(self, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> list[Team]:
        return await team_repository.for_organisation(self.organisation_id)


class CreateTeamService(BaseService):
    def __init__(self, organisation_id, *, name: str, description: str):
        self.organisation_id = organisation_id
        self.name = name
        self.description = description

    async def process(self, *args: Any, **kwargs: Any) -> Team:
        try:
            return await team_repository.acreate(
                organisation=await _organisation(self.organisation_id),
                name=self.name,
                description=self.description,
            )
        except IntegrityError as exc:
            raise ValidationError("A team with that name already exists.") from exc


class ListAgentsService(BaseService):
    def __init__(self, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> list[AgentProfile]:
        return await agent_profile_repository.for_organisation(self.organisation_id)


class GetAgentService(BaseService):
    def __init__(self, organisation_id, profile_id: UUID):
        self.organisation_id = organisation_id
        self.profile_id = profile_id

    async def process(self, *args: Any, **kwargs: Any) -> AgentProfile:
        profile = await agent_profile_repository.in_organisation(
            organisation_id=self.organisation_id,
            profile_id=self.profile_id,
        )
        if profile is None:
            raise Http404

        return profile


class CreateAgentService(BaseService):
    def __init__(
        self, organisation_id, *, membership_id, team_id, max_concurrent_voice
    ):
        self.organisation_id = organisation_id
        self.membership_id = membership_id
        self.team_id = team_id
        self.max_concurrent_voice = max_concurrent_voice

    async def process(self, *args: Any, **kwargs: Any) -> AgentProfile:
        organisation = await _organisation(self.organisation_id)
        membership = await membership_repository.afilter_first(
            related_objects=["user"],
            organisation=organisation,
            id=self.membership_id,
        )
        if membership is None:
            raise Http404

        team = None

        if self.team_id:
            team = await team_repository.in_organisation(
                organisation=organisation, team_id=self.team_id
            )
            if team is None:
                raise Http404

        if membership.role != OrganisationMembership.Role.AGENT:
            raise ValidationError(
                "Escalation profiles can only be created for the agent role."
            )

        assert_same_organisation(
            organisation=organisation,
            objects=[("membership", membership), ("team", team)],
        )

        try:
            return await agent_profile_repository.acreate(
                organisation=organisation,
                membership=membership,
                team=team,
                preferred_delivery=AgentProfile.DeliveryChannel.WEBRTC,
                max_concurrent_voice=self.max_concurrent_voice,
            )
        except IntegrityError as exc:
            raise ValidationError(
                "This member already has an escalation profile."
            ) from exc
