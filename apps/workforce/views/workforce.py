"""Team and escalation-agent routes."""

from uuid import UUID

from ninja import Router
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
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


@router.get("/teams", response=list[TeamRead])
@paginate(PageEnvelope)
@require_permission(Permission.WORKFORCE_READ)
async def list_teams(request):
    """The organisation's teams of agents.

    Used by: no app screen yet.
    """

    return await ListTeamsService(request.auth.organisation_id).process()


@router.post("/teams", response={201: TeamRead})
@require_permission(Permission.WORKFORCE_MANAGE)
async def post_team(request, payload: TeamCreate):
    """Create a team.

    Used by: no app screen yet.
    """

    try:
        team = await CreateTeamService(
            request.auth.organisation_id,
            name=payload.name,
            description=payload.description,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, team


@router.get("/agents", response=list[AgentProfileRead])
@paginate(PageEnvelope)
@require_permission(Permission.WORKFORCE_READ)
async def list_agents(request):
    """People who handle conversations, with their team and capacity.

    Used by: web Agents (/app/supervisor/agents) and Settings > Team.
    """

    return await ListAgentsService(request.auth.organisation_id).process()


@router.post("/agents", response={201: AgentProfileRead})
@require_permission(Permission.WORKFORCE_MANAGE)
async def post_agent(request, payload: AgentProfileCreate):
    """Give a member an agent profile, so conversations can be offered to them.

    Used by: no app screen yet.
    """

    try:
        profile = await CreateAgentService(
            request.auth.organisation_id,
            membership_id=payload.membership_id,
            team_id=payload.team_id,
            max_concurrent_voice=payload.max_concurrent_voice,
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return 201, profile


@router.get("/agents/{profile_id}", response=AgentProfileRead)
@require_permission(Permission.WORKFORCE_READ)
async def get_agent(request, profile_id: UUID):
    """One person's agent profile.

    Used by: web agent page (/app/supervisor/agents/[id]).
    """

    return await GetAgentService(request.auth.organisation_id, profile_id).process()
