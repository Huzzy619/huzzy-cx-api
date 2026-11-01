"""Escalation teams and agent profiles."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from asgiref.sync import sync_to_async
from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, transaction
from django.http import Http404

from apps.common.base_service import BaseService
from apps.common.exceptions import ValidationError
from apps.common.tenancy import assert_same_organisation
from apps.identity.models import OrganisationMembership
from apps.identity.repositories import membership_repository
from apps.organisations.repositories import organisation_repository
from apps.workforce.models import AgentProfile, Team
from apps.workforce.repositories import agent_profile_repository, team_repository


def _organisation(organisation_id):
    try:
        return organisation_repository.get(pk=organisation_id)
    except ObjectDoesNotExist as exc:
        raise Http404 from exc


@transaction.atomic
def create_team(*, organisation, name: str, description: str = "") -> Team:
    try:
        return team_repository.create(
            organisation=organisation,
            name=name,
            description=description,
        )
    except IntegrityError as exc:
        raise ValidationError("A team with that name already exists.") from exc


@transaction.atomic
def create_agent_profile(
    *,
    organisation,
    membership: OrganisationMembership,
    team: Team | None,
    max_concurrent_voice: int,
) -> AgentProfile:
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
        return await sync_to_async(team_repository.for_organisation)(
            self.organisation_id
        )


class CreateTeamService(BaseService):
    def __init__(self, organisation_id, *, name: str, description: str):
        self.organisation_id = organisation_id
        self.name = name
        self.description = description

    async def process(self, *args: Any, **kwargs: Any) -> Team:
        def _run():
            return create_team(
                organisation=_organisation(self.organisation_id),
                name=self.name,
                description=self.description,
            )

        return await sync_to_async(_run)()


class ListAgentsService(BaseService):
    def __init__(self, organisation_id):
        self.organisation_id = organisation_id

    async def process(self, *args: Any, **kwargs: Any) -> list[AgentProfile]:
        return await sync_to_async(agent_profile_repository.for_organisation)(
            self.organisation_id
        )


class GetAgentService(BaseService):
    def __init__(self, organisation_id, profile_id: UUID):
        self.organisation_id = organisation_id
        self.profile_id = profile_id

    async def process(self, *args: Any, **kwargs: Any) -> AgentProfile:
        def _run():
            profile = agent_profile_repository.in_organisation(
                organisation_id=self.organisation_id,
                profile_id=self.profile_id,
            )
            if profile is None:
                raise Http404
            return profile

        return await sync_to_async(_run)()


class CreateAgentService(BaseService):
    def __init__(
        self, organisation_id, *, membership_id, team_id, max_concurrent_voice
    ):
        self.organisation_id = organisation_id
        self.membership_id = membership_id
        self.team_id = team_id
        self.max_concurrent_voice = max_concurrent_voice

    async def process(self, *args: Any, **kwargs: Any) -> AgentProfile:
        def _run():
            organisation = _organisation(self.organisation_id)
            membership = membership_repository.filter_first(
                organisation=organisation, id=self.membership_id
            )
            if membership is None:
                raise Http404
            team = None
            if self.team_id:
                team = team_repository.in_organisation(
                    organisation=organisation, team_id=self.team_id
                )
                if team is None:
                    raise Http404
            return create_agent_profile(
                organisation=organisation,
                membership=membership,
                team=team,
                max_concurrent_voice=self.max_concurrent_voice,
            )

        return await sync_to_async(_run)()
