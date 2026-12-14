"""Analytics API (S27, FLEET-20): server-side figures over the full range."""

from uuid import UUID

from ninja import Router

from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.interactions.services.analytics import (
    AgentPerformanceService,
    AgentsAnalyticsService,
    AnalyticsSummaryService,
    EscalationReasonsService,
)

router = Router(tags=["analytics"], auth=UniversalAuthBearer())


@router.get("/summary", response=dict, url_name="analytics_summary")
@require_permission(Permission.ANALYTICS_READ)
async def get_summary(
    request,
    from_: str | None = None,
    to: str | None = None,
    compare: str | None = None,
    include_simulation: bool = False,
    mode: str = "real",
    voice_agent_id: UUID | None = None,
):
    return await AnalyticsSummaryService(
        organisation_id=request.auth.organisation_id,
        frm=request.GET.get("from") or from_,
        to=to,
        compare=compare,
        include_simulation=include_simulation,
        mode=mode,
        voice_agent_id=voice_agent_id,
    ).process()


@router.get("/escalation-reasons", response=dict)
@require_permission(Permission.ANALYTICS_READ)
async def get_escalation_reasons(
    request,
    to: str | None = None,
    include_simulation: bool = False,
    mode: str = "real",
    voice_agent_id: UUID | None = None,
):
    return await EscalationReasonsService(
        organisation_id=request.auth.organisation_id,
        frm=request.GET.get("from"),
        to=to,
        include_simulation=include_simulation,
        mode=mode,
        voice_agent_id=voice_agent_id,
    ).process()


@router.get("/agents", response=dict)
@require_permission(Permission.ANALYTICS_READ)
async def get_agents(
    request, to: str | None = None, include_simulation: bool = False, mode: str = "real"
):
    return await AgentsAnalyticsService(
        organisation_id=request.auth.organisation_id,
        frm=request.GET.get("from"),
        to=to,
        include_simulation=include_simulation,
        mode=mode,
    ).process()


@router.get("/agents/{agent_id}", response=dict)
@require_permission(Permission.ANALYTICS_READ)
async def get_agent_performance(
    request,
    agent_id: UUID,
    to: str | None = None,
    include_simulation: bool = False,
    mode: str = "real",
):
    """STUDIO-50: the fleet metrics for one agent, split by version."""

    return await AgentPerformanceService(
        organisation_id=request.auth.organisation_id,
        agent_id=agent_id,
        frm=request.GET.get("from"),
        to=to,
        include_simulation=include_simulation,
        mode=mode,
    ).process()
