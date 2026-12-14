"""Internal routes the Temporal worker calls. No public access."""

from ninja import Router

from apps.assistant.index.writer import index_interaction
from apps.common.org_path import require_body_matches_path
from apps.interactions.permissions import TemporalWorkerAuth
from apps.interactions.schemas import PostcallIn

router = Router(tags=["assistant-internal"], auth=TemporalWorkerAuth())


@router.post("/index", response={200: dict})
async def index(request, payload: PostcallIn):
    """Index a conversation once post-call enrichment is done (ASK-CI-31)."""

    require_body_matches_path(request, payload.organisation_id)
    return await index_interaction(
        interaction_id=payload.interaction_id,
        organisation_id=payload.organisation_id,
    )
