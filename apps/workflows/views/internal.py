"""Temporal worker entry. Node side effects stay on the API."""

from ninja import Router

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.org_path import require_body_matches_path
from apps.interactions.permissions import TemporalWorkerAuth
from apps.workflows.schemas import NodeIn
from apps.workflows.services.nodes import apply_node

router = Router(tags=["workflows-internal"], auth=TemporalWorkerAuth())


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
        raise kora_http(exc) from exc
