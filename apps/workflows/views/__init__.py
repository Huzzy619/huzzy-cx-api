"""Designer routes. The body is the xyflow document."""

from uuid import UUID

from ninja import Query, Router
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission
from apps.workflows.cache import workflow_definition_cache, workflow_definitions_cache
from apps.workflows.schemas import AgentVersionOut, DefinitionIn, DraftIn, RunIn
from apps.workflows.services.agent_versions import named_agent_versions
from apps.workflows.services.execution.runs import (
    create_run,
    list_runs,
    load_run,
    run_path,
)
from apps.workflows.services.publish import (
    check_unsaved,
    create_definition,
    create_draft_from_version,
    list_definitions,
    list_versions,
    load_definition,
    load_version,
    publish_definition,
    save_draft,
    validate_draft,
)
from apps.workflows.utils import definition_body, run_body, version_body

router = Router(tags=["workflows"], auth=UniversalAuthBearer())


@router.get("/definitions", response=list[dict])
@paginate(PageEnvelope)
@require_permission(Permission.WORKFLOWS_READ)
async def get_definitions(request):
    """The organisation's workflows.

    Used by: web Workflows (/app/designer/workflows), and the routing choices on
    campaigns, Messaging and Telephony.
    """

    org_id = request.auth.organisation_id

    async def build() -> list[dict]:
        rows = await list_definitions(organisation_id=org_id)
        return [await definition_body(row) for row in rows]

    return await workflow_definitions_cache.aget_or_build(build, scope_id=org_id)


@router.post("/definitions", response={200: dict})
@require_permission(Permission.WORKFLOWS_EDIT)
async def post_definition(request, payload: DefinitionIn):
    """Create a workflow with a first draft.

    Used by: web Workflows, New workflow.
    """

    try:
        row = await create_definition(
            organisation_id=request.auth.organisation_id,
            name=payload.name,
            channel_scope=payload.channel_scope,
            draft=payload.draft,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return await definition_body(row)


@router.get("/definitions/{definition_id}", response={200: dict})
@require_permission(Permission.WORKFLOWS_READ)
async def get_definition(request, definition_id: UUID):
    """One workflow, with its draft.

    Used by: web workflow builder (/app/designer/workflows/[id]) and its Runs page.
    """

    org_id = request.auth.organisation_id

    async def build() -> dict:
        row = await load_definition(organisation_id=org_id, definition_id=definition_id)
        return await definition_body(row)

    try:
        return await workflow_definition_cache.aget_or_build(
            build, definition_id, scope_id=org_id
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.put("/definitions/{definition_id}/draft", response={200: dict})
@require_permission(Permission.WORKFLOWS_EDIT)
async def put_draft(request, definition_id: UUID, payload: DraftIn):
    """Save the draft drawing. Live conversations keep using the published version.

    Used by: web workflow builder, as the person edits.
    """

    try:
        row = await save_draft(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
            document={
                "schema_version": payload.schema_version,
                "nodes": payload.nodes,
                "edges": payload.edges,
            },
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return await definition_body(row)


@router.post("/definitions/{definition_id}/validate", response={200: dict})
@require_permission(Permission.WORKFLOWS_EDIT)
async def post_validate(request, definition_id: UUID):
    """Check the saved draft.

    The builder checks unsaved changes through ``/check`` instead.

    Used by: no app calls it now.
    """

    try:
        return await validate_draft(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/definitions/{definition_id}/check", response={200: dict})
@require_permission(Permission.WORKFLOWS_EDIT)
async def post_check(request, definition_id: UUID, payload: DraftIn):
    """Check the drawing sent here; nothing is saved.

    Used by: web workflow builder, problems list.
    """

    try:
        return await check_unsaved(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
            document=payload.dict(),
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/definitions/{definition_id}/publish", response={200: dict})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def post_publish(request, definition_id: UUID):
    """Check the draft and make it the live version.

    Used by: web workflow builder, Publish.
    """

    try:
        return await publish_definition(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
            user_id=request.auth.user_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.get("/definitions/{definition_id}/runs", response=list[dict])
@paginate(PageEnvelope)
@require_permission(Permission.WORKFLOWS_READ)
async def get_definition_runs(request, definition_id: UUID):
    """A workflow's runs.

    Used by: web workflow Runs page (/app/designer/workflows/[id]/runs).
    """

    try:
        rows = await list_runs(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return [await run_body(row) for row in rows]


@router.post("/definitions/{definition_id}/runs", response={200: dict})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def post_run(request, definition_id: UUID, payload: RunIn):
    """Start a run by hand.

    Used by: no app screen; conversations and campaigns start runs on their own.
    """

    try:
        row = await create_run(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
            state=payload.state,
            interaction_id=payload.interaction_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return await run_body(row)


@router.get("/runs/{run_id}", response={200: dict})
@require_permission(Permission.WORKFLOWS_READ)
async def get_run(request, run_id: UUID):
    """One run with its steps. The builder reads ``/runs/{run_id}/path`` instead.

    Used by: no app calls it yet.
    """

    try:
        row = await load_run(
            organisation_id=request.auth.organisation_id,
            run_id=run_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return await run_body(row, detail=True)


@router.get("/agent-versions", response=list[AgentVersionOut])
@require_permission(Permission.WORKFLOWS_READ)
async def get_agent_versions(request, ids: Query[list[UUID]]):
    """The names of agent versions a workflow points to, by id.

    Used by: web workflow builder, agent step.
    """

    return await named_agent_versions(
        organisation_id=request.auth.organisation_id, ids=ids
    )


@router.get("/definitions/{definition_id}/versions", response=list[dict])
@require_permission(Permission.WORKFLOWS_READ)
async def get_versions(request, definition_id: UUID):
    """A workflow's published versions.

    Used by: no app calls it yet.
    """

    try:
        rows = await list_versions(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return [version_body(row) for row in rows]


@router.get("/definitions/{definition_id}/versions/{version}", response={200: dict})
@require_permission(Permission.WORKFLOWS_READ)
async def get_version(request, definition_id: UUID, version: int):
    """One published version, with its drawing.

    Used by: web workflow builder, when viewing the live version.
    """

    try:
        row = await load_version(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
            version=version,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return version_body(row, document=True)


@router.post("/definitions/{definition_id}/drafts", response={200: dict})
@require_permission(Permission.WORKFLOWS_PUBLISH)
async def post_draft_from_version(request, definition_id: UUID, from_version: int):
    """Replace the draft with a published version.

    Used by: web workflow builder, when editing from a published version.
    """

    try:
        await create_draft_from_version(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
            version=from_version,
            user_id=request.auth.user_id,
        )
        row = await load_definition(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    return await definition_body(row)


@router.get("/definitions/{definition_id}/runs/{run_id}/path", response={200: dict})
@require_permission(Permission.WORKFLOWS_READ)
async def get_run_path(request, definition_id: UUID, run_id: UUID):
    """The path a run took through the drawing.

    Used by: web workflow builder, when a run is opened from the Runs page.
    """

    try:
        return await run_path(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
            run_id=run_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
