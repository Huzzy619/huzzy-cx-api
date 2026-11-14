"""Org-scoped integration connect routes."""

from __future__ import annotations

from uuid import UUID

from ninja import Router
from ninja.pagination import paginate

from apps.common.exceptions import NotFoundError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer
from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.integrations.schemas import (
    McpSourceCreate,
    OpenApiSourceCreate,
    SourceRead,
    ToolRead,
)
from apps.integrations.services import connect

router = Router(tags=["integrations"], auth=UniversalAuthBearer())


def _source(source) -> SourceRead:
    return SourceRead(
        id=source.id,
        name=source.name,
        source_type=source.source_type,
        status=source.status,
        auth_type=source.auth_type,
        base_url=source.base_url,
        mcp_server_url=source.mcp_server_url,
        last_error_class=source.last_error_class,
    )


def _tool(tool) -> ToolRead:
    return ToolRead(
        id=tool.id,
        name=tool.name,
        description=tool.description,
        action_tier=tool.action_tier,
        status=tool.status,
        requires_idv=tool.requires_idv,
        speech_hint=tool.speech_hint,
        proposed_by=tool.proposed_by,
        http_method=tool.http_method,
        http_path=tool.http_path,
        mcp_tool_name=tool.mcp_tool_name,
    )


@router.get("/sources", response=list[SourceRead])
@paginate(PageEnvelope)
async def list_sources(request):
    request.auth.require(Permission.WORKFLOWS_PUBLISH)

    rows = IntegrationSource.objects.filter(
        organisation_id=request.auth.organisation_id
    )
    return [_source(source) async for source in rows]


@router.get("/sources/{source_id}/tools", response=list[ToolRead])
@paginate(PageEnvelope)
async def list_source_tools(request, source_id: str):
    request.auth.require(Permission.WORKFLOWS_PUBLISH)

    source = await IntegrationSource.objects.filter(
        id=source_id, organisation_id=request.auth.organisation_id
    ).afirst()
    if source is None:
        raise NotFoundError("Not found.")
    rows = ToolDefinition.objects.filter(source=source)
    return [_tool(tool) async for tool in rows]


@router.post("/sources/openapi", response={201: SourceRead})
async def post_openapi(request, payload: OpenApiSourceCreate):
    request.auth.require(Permission.WORKFLOWS_PUBLISH)
    source = await connect.register_openapi(
        organisation_id=request.auth.organisation_id,
        name=payload.name,
        base_url=payload.base_url,
        spec=payload.spec,
        spec_url=payload.spec_url,
        auth_type=payload.auth_type,
        secret=payload.secret,
    )
    return 201, _source(source)


@router.post("/sources/mcp", response={201: SourceRead})
async def post_mcp(request, payload: McpSourceCreate):
    request.auth.require(Permission.WORKFLOWS_PUBLISH)
    source = await connect.register_mcp(
        organisation_id=request.auth.organisation_id,
        name=payload.name,
        mcp_server_url=payload.mcp_server_url,
        auth_type=payload.auth_type,
        secret=payload.secret,
    )
    return 201, _source(source)


@router.post("/sources/{source_id}/test", response=SourceRead)
async def post_test(request, source_id: UUID):
    request.auth.require(Permission.WORKFLOWS_PUBLISH)
    source = await connect.test_source(
        organisation_id=request.auth.organisation_id,
        source_id=source_id,
    )
    return _source(source)


@router.post("/sources/{source_id}/propose", response=list[ToolRead])
async def post_propose(request, source_id: UUID):
    request.auth.require(Permission.WORKFLOWS_PUBLISH)
    tools = await connect.propose_source(
        organisation_id=request.auth.organisation_id,
        source_id=source_id,
    )
    return [_tool(tool) for tool in tools]


@router.post("/sources/{source_id}/rediscover", response=list[ToolRead])
async def post_rediscover(request, source_id: UUID):
    request.auth.require(Permission.WORKFLOWS_PUBLISH)
    tools = await connect.rediscover_source(
        organisation_id=request.auth.organisation_id,
        source_id=source_id,
    )
    return [_tool(tool) for tool in tools]


@router.post(
    "/sources/{source_id}/tools/{tool_id}/accept",
    response=ToolRead,
)
async def post_accept(request, source_id: UUID, tool_id: UUID):
    request.auth.require(Permission.WORKFLOWS_PUBLISH)
    tool = await connect.accept_tool(
        organisation_id=request.auth.organisation_id,
        source_id=source_id,
        tool_id=tool_id,
    )
    return _tool(tool)


@router.post(
    "/sources/{source_id}/tools/{tool_id}/disable",
    response=ToolRead,
)
async def post_disable(request, source_id: UUID, tool_id: UUID):
    request.auth.require(Permission.WORKFLOWS_PUBLISH)
    tool = await connect.disable_tool(
        organisation_id=request.auth.organisation_id,
        source_id=source_id,
        tool_id=tool_id,
    )
    return _tool(tool)
