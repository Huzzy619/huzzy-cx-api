"""Escalation workforce routes: teams and agent profiles."""

from __future__ import annotations

from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Router
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer
from apps.identity.models import OrganisationMembership
from apps.organisations.models import Organisation
from apps.workforce.models import AgentProfile, Team
from apps.workforce.schemas import (
    AgentProfileCreate,
    AgentProfileRead,
    TeamCreate,
    TeamRead,
)
from apps.workforce.services import create_agent_profile, create_team

router = Router(tags=["workforce"], auth=UniversalAuthBearer())


def _organisation(request) -> Organisation:
    return get_object_or_404(Organisation, pk=request.auth.organisation_id)


@router.get("/teams", response=list[TeamRead])
def list_teams(request):
    request.auth.require(Permission.WORKFORCE_READ)
    return Team.objects.filter(organisation_id=request.auth.organisation_id).order_by(
        "name"
    )


@router.post("/teams", response={201: TeamRead})
def post_team(request, payload: TeamCreate):
    request.auth.require(Permission.WORKFORCE_MANAGE)
    try:
        team = create_team(
            organisation=_organisation(request),
            name=payload.name,
            description=payload.description,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return 201, team


@router.get("/agents", response=list[AgentProfileRead])
def list_agents(request):
    request.auth.require(Permission.WORKFORCE_READ)
    return AgentProfile.objects.filter(
        organisation_id=request.auth.organisation_id
    ).order_by("-created_at")


@router.post("/agents", response={201: AgentProfileRead})
def post_agent(request, payload: AgentProfileCreate):
    request.auth.require(Permission.WORKFORCE_MANAGE)
    organisation = _organisation(request)
    membership = get_object_or_404(
        OrganisationMembership.objects.filter(organisation=organisation),
        id=payload.membership_id,
    )
    team = None
    if payload.team_id:
        team = get_object_or_404(
            Team.objects.filter(organisation=organisation),
            id=payload.team_id,
        )
    try:
        profile = create_agent_profile(
            organisation=organisation,
            membership=membership,
            team=team,
            max_concurrent_voice=payload.max_concurrent_voice,
        )
    except KoraError as exc:
        raise HttpError(exc.http_status, exc.message) from exc
    return 201, profile


@router.get("/agents/{profile_id}", response=AgentProfileRead)
def get_agent(request, profile_id: UUID):
    request.auth.require(Permission.WORKFORCE_READ)
    return get_object_or_404(
        AgentProfile.objects.filter(organisation_id=request.auth.organisation_id),
        id=profile_id,
    )
