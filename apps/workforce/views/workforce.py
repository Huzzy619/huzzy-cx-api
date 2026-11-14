"""Team and escalation-agent routes."""

from __future__ import annotations

from uuid import UUID

from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer
from apps.workforce.schemas import (
    AgentProfileCreate,
    AgentProfileRead,
    TeamCreate,
    TeamRead,
)
from apps.workforce.services.workforce import (
    CreateAgentService,
    CreateTeamService,
    GetAgentService,
    ListAgentsService,
    ListTeamsService,
)

router = Router(tags=["workforce"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


@router.get("/teams", response=list[TeamRead])
@paginate(PageEnvelope)
async def list_teams(request):
    request.auth.require(Permission.WORKFORCE_READ)
    return await ListTeamsService(request.auth.organisation_id).process()


@router.post("/teams", response={201: TeamRead})
async def post_team(request, payload: TeamCreate):
    request.auth.require(Permission.WORKFORCE_MANAGE)
    try:
        team = await CreateTeamService(
            request.auth.organisation_id,
            name=payload.name,
            description=payload.description,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, team


@router.get("/agents", response=list[AgentProfileRead])
@paginate(PageEnvelope)
async def list_agents(request):
    request.auth.require(Permission.WORKFORCE_READ)
    return await ListAgentsService(request.auth.organisation_id).process()


@router.post("/agents", response={201: AgentProfileRead})
async def post_agent(request, payload: AgentProfileCreate):
    request.auth.require(Permission.WORKFORCE_MANAGE)
    try:
        profile = await CreateAgentService(
            request.auth.organisation_id,
            membership_id=payload.membership_id,
            team_id=payload.team_id,
            max_concurrent_voice=payload.max_concurrent_voice,
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, profile


@router.get("/agents/{profile_id}", response=AgentProfileRead)
async def get_agent(request, profile_id: UUID):
    request.auth.require(Permission.WORKFORCE_READ)
    return await GetAgentService(request.auth.organisation_id, profile_id).process()
