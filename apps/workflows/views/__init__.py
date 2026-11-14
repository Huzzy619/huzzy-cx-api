"""Designer routes. The body is the xyflow document."""

from __future__ import annotations

from uuid import UUID

from ninja import Router, Schema
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.common.exceptions import KoraError
from apps.common.pagination import PageEnvelope
from apps.common.security import UniversalAuthBearer
from apps.workflows.models import WorkflowDefinition, WorkflowRun
from apps.workflows.services.publish import (
    create_definition,
    list_definitions,
    load_definition,
    publish_definition,
    save_draft,
    validate_draft,
)
from apps.workflows.services.runs import create_run, list_runs, load_run

router = Router(tags=["workflows"], auth=UniversalAuthBearer())


class DefinitionIn(Schema):
    name: str
    channel_scope: str = "any"


class DraftIn(Schema):
    schema_version: int = 1
    nodes: list[dict]
    edges: list[dict]


class RunIn(Schema):
    interaction_id: UUID | None = None
    state: dict = {}


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


async def _definition_body(row: WorkflowDefinition) -> dict:
    bindings = [binding async for binding in row.triggers.all()]
    trigger = bindings[0].event_type if bindings else ""
    version = row.active_version.version_int if row.active_version_id else None
    return {
        "id": str(row.id),
        "name": row.name,
        "status": row.status,
        "channel_scope": row.channel_scope,
        "draft": row.draft_json or {"schema_version": 1, "nodes": [], "edges": []},
        "published_version": version,
        "trigger": trigger,
        "updated_at": row.updated_at.isoformat(),
    }


async def _run_body(row: WorkflowRun, *, detail: bool = False) -> dict:
    snapshot = row.snapshot or {"node_id": None, "phase": row.status}
    body = {
        "id": str(row.id),
        "definition_id": str(row.definition_id),
        "status": row.status,
        "version": row.dag_version.version_int,
        "version_id": str(row.dag_version_id),
        "node_id": snapshot.get("node_id"),
        "phase": snapshot.get("phase") or row.status,
        "snapshot": snapshot,
        "created_at": row.created_at.isoformat(),
    }
    if detail:
        body["nodes"] = [
            {
                "node_id": item.node_id,
                "status": item.status,
                "output": item.output_summary,
                "error": item.error,
            }
            async for item in row.nodes.all()
        ]
        body["state"] = row.state_json or {}
    return body


@router.get("/definitions", response=list[dict])
@paginate(PageEnvelope)
async def get_definitions(request):
    rows = await list_definitions(organisation_id=request.auth.organisation_id)
    return [await _definition_body(row) for row in rows]


@router.post("/definitions", response={200: dict})
async def post_definition(request, payload: DefinitionIn):
    try:
        row = await create_definition(
            organisation_id=request.auth.organisation_id,
            name=payload.name,
            channel_scope=payload.channel_scope,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return await _definition_body(row)


@router.get("/definitions/{definition_id}", response={200: dict})
async def get_definition(request, definition_id: UUID):
    try:
        row = await load_definition(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return await _definition_body(row)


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
        raise _http(exc) from exc
    return await _definition_body(row)


@router.post("/definitions/{definition_id}/validate", response={200: dict})
async def post_validate(request, definition_id: UUID):
    try:
        return await validate_draft(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc


@router.post("/definitions/{definition_id}/publish", response={200: dict})
async def post_publish(request, definition_id: UUID):
    try:
        return await publish_definition(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
            user_id=request.auth.user_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc


@router.get("/definitions/{definition_id}/runs", response=list[dict])
@paginate(PageEnvelope)
async def get_definition_runs(request, definition_id: str):
    try:
        rows = await list_runs(
            organisation_id=request.auth.organisation_id,
            definition_id=definition_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return [await _run_body(row) for row in rows]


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
        raise _http(exc) from exc
    return await _run_body(row)


@router.get("/runs/{run_id}", response={200: dict})
async def get_run(request, run_id: UUID):
    try:
        row = await load_run(
            organisation_id=request.auth.organisation_id,
            run_id=run_id,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return await _run_body(row, detail=True)
