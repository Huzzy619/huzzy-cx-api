"""Temporal worker entry. Node side effects stay on the API."""

from __future__ import annotations

from uuid import UUID

from ninja import Router, Schema
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.common.org_path import require_body_matches_path
from apps.interactions.permissions import TemporalWorkerAuth
from apps.workflows.services.nodes import apply_node

router = Router(tags=["workflows-internal"], auth=TemporalWorkerAuth())


class NodeIn(Schema):
    run_id: UUID
    organisation_id: UUID
    correlation_id: str = ""
    node: dict = {}
    state: dict = {}
    phase: str = "execute"
    output: dict = {}


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


@router.post("/node", response={200: dict})
async def post_node(request, payload: NodeIn):
    require_body_matches_path(request, payload.organisation_id)
    try:
        return await apply_node(
            run_id=payload.run_id,
            organisation_id=payload.organisation_id,
            node=payload.node,
            state=payload.state,
            phase=payload.phase,
            output=payload.output,
        )
    except KoraError as exc:
        raise _http(exc) from exc
