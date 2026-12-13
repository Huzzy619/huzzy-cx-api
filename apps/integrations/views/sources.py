"""Org-scoped integration connect routes."""

from uuid import UUID

from django.http import Http404
from ninja import Query, Router
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.common.exceptions import KoraError, NotFoundError
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.integrations.cache import source_tools_cache, sources_cache
from apps.integrations.schemas import (
    McpSourceCreate,
    OpenApiSourceCreate,
    SourceCredentialsUpdate,
    SourceRead,
    ToolRead,
    ToolUpdate,
)
from apps.integrations.services import connect
from apps.integrations.services.sources import (
    GetSourceService,
    ListSourcesService,
    ListSourceToolsService,
)

router = Router(tags=["integrations"], auth=UniversalAuthBearer())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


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


async def _tools(organisation_id, tools) -> list[ToolRead]:
    from apps.integrations.services.execute import tools_needing_verified

    tools = list(tools)
    needed = await tools_needing_verified(organisation_id, tools)
    return [_tool(tool, verified=tool.name in needed) for tool in tools]


def _tool(tool, *, verified: bool | None = None) -> ToolRead:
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
        hra_code=tool.hra_code or "",
        requires_verified_customer=tool.requires_idv if verified is None else verified,
        classification_locked=tool.classification_locked,
    )


@router.get("/sources", response=list[SourceRead])
@paginate(PageEnvelope)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def list_sources(request):
    org_id = request.auth.organisation_id

    async def build() -> list[SourceRead]:
        rows = await ListSourcesService(org_id).process()
        return [_source(source) for source in rows]

    return await sources_cache.aget_or_build(build, scope_id=org_id)


@router.post("/sources/openapi", response={201: SourceRead})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def post_openapi(request, payload: OpenApiSourceCreate):
    try:
        source = await connect.register_openapi(
            organisation_id=request.auth.organisation_id,
            name=payload.name,
            base_url=payload.base_url,
            spec=payload.spec,
            spec_url=payload.spec_url,
            auth_type=payload.auth_type,
            secret=payload.secret,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, _source(source)


@router.post("/sources/mcp", response={201: SourceRead})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def post_mcp(request, payload: McpSourceCreate):
    try:
        source = await connect.register_mcp(
            organisation_id=request.auth.organisation_id,
            name=payload.name,
            mcp_server_url=payload.mcp_server_url,
            auth_type=payload.auth_type,
            secret=payload.secret,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, _source(source)


@router.get("/sources/{source_id}", response=SourceRead)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def get_source(request, source_id: UUID):
    try:
        source = await GetSourceService(
            request.auth.organisation_id, source_id
        ).process()
    except Http404 as exc:
        raise HttpError(404, "Integration source not found.") from exc
    return _source(source)


@router.get("/sources/{source_id}/tools", response=list[ToolRead])
@paginate(PageEnvelope)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def list_source_tools(request, source_id: str):
    org_id = request.auth.organisation_id

    async def build() -> list[ToolRead]:
        rows = await ListSourceToolsService(org_id, source_id).process()
        return await _tools(org_id, rows)

    try:
        return await source_tools_cache.aget_or_build(build, source_id, scope_id=org_id)
    except NotFoundError as exc:
        raise _http(exc) from exc


@router.post("/sources/{source_id}/test", response=SourceRead)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def post_test(request, source_id: UUID):
    try:
        source = await connect.test_source(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return _source(source)


@router.post("/sources/{source_id}/credentials", response=SourceRead)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def post_credentials(request, source_id: UUID, payload: SourceCredentialsUpdate):
    try:
        source = await connect.rotate_credentials(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
            auth_type=payload.auth_type,
            secret=payload.secret,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return _source(source)


@router.delete("/sources/{source_id}", response={204: None})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def delete_source(
    request,
    source_id: UUID,
    force: bool = Query(False),  # type: ignore[misc]
):
    try:
        await connect.delete_source(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
            force=force,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return 204, None


@router.post("/sources/{source_id}/propose", response=list[ToolRead])
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def post_propose(request, source_id: UUID):
    try:
        tools = await connect.propose_source(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return await _tools(request.auth.organisation_id, tools)


@router.post("/sources/{source_id}/rediscover", response=list[ToolRead])
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def post_rediscover(request, source_id: UUID):
    try:
        tools = await connect.rediscover_source(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return await _tools(request.auth.organisation_id, tools)


@router.patch(
    "/sources/{source_id}/tools/{tool_id}",
    response=ToolRead,
)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def patch_tool(request, source_id: UUID, tool_id: UUID, payload: ToolUpdate):
    try:
        tool = await connect.update_tool(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
            tool_id=tool_id,
            hra_code=payload.hra_code,
            action_tier=payload.action_tier,
            requires_idv=payload.requires_idv,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return (await _tools(request.auth.organisation_id, [tool]))[0]


@router.post(
    "/sources/{source_id}/tools/{tool_id}/accept",
    response=ToolRead,
)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def post_accept(request, source_id: UUID, tool_id: UUID):
    try:
        tool = await connect.accept_tool(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
            tool_id=tool_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return (await _tools(request.auth.organisation_id, [tool]))[0]


@router.post(
    "/sources/{source_id}/tools/{tool_id}/disable",
    response=ToolRead,
)
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def post_disable(request, source_id: UUID, tool_id: UUID):
    try:
        tool = await connect.disable_tool(
            organisation_id=request.auth.organisation_id,
            source_id=source_id,
            tool_id=tool_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return (await _tools(request.auth.organisation_id, [tool]))[0]
