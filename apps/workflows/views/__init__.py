"""Designer routes. The body is the xyflow document."""

from uuid import UUID

from ninja import Router
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.security import UniversalAuthBearer
from apps.workflows.schemas import DefinitionIn, DraftIn, RunIn
from apps.workflows.services.publish import (
    create_definition,
    list_definitions,
    load_definition,
    publish_definition,
    save_draft,
    validate_draft,
)
from apps.workflows.services.runs import create_run, list_runs, load_run
from apps.workflows.utils import definition_body, run_body

router = Router(tags=["workflows"], auth=UniversalAuthBearer())


@router.get("/definitions", response=list[dict])
@paginate(PageEnvelope)
async def get_definitions(request):
    rows = await list_definitions(organisation_id=request.auth.organisation_id)
    return [await definition_body(row) for row in rows]


@router.post("/definitions", response={200: dict})
async def post_definition(request, payload: DefinitionIn):
    try:
        row = await create_definition(
            organisation_id=request.auth.organisation_id,
            name=payload.name,
            channel_scope=payload.channel_scope,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return await definition_body(row)


@router.get("/definitions/{definition_id}", response={200: dict})
async def get_definition(request, definition_id: UUID):
    try:
        row = await load_definition(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return await definition_body(row)


@router.put("/definitions/{definition_id}/draft", response={200: dict})
async def put_draft(request, definition_id: UUID, payload: DraftIn):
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
async def post_validate(request, definition_id: UUID):
    try:
        return await validate_draft(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/definitions/{definition_id}/publish", response={200: dict})
async def post_publish(request, definition_id: UUID):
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
async def get_definition_runs(request, definition_id: str):
    try:
        rows = await list_runs(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return [await run_body(row) for row in rows]


@router.post("/definitions/{definition_id}/runs", response={200: dict})
async def post_run(request, definition_id: UUID, payload: RunIn):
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
async def get_run(request, run_id: UUID):
    try:
        row = await load_run(
            organisation_id=request.auth.organisation_id,
            run_id=run_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc
    return await run_body(row, detail=True)
