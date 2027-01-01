"""Internal routes the Temporal worker calls. No public access."""

from ninja import Router

from apps.assistant.index.writer import index_interaction
from apps.assistant.plans import execution
from apps.assistant.schemas import InsightWorkIn, PlanWorkIn
from apps.assistant.services.personal import insights
from apps.common.org_path import require_body_matches_path
from apps.interactions.permissions import TemporalWorkerAuth
from apps.interactions.schemas import PostcallIn

router = Router(tags=["assistant-internal"], auth=TemporalWorkerAuth())


@router.post("/index", response={200: dict})
async def index(request, payload: PostcallIn):
    """Index a conversation once post-call enrichment is done (ASK-CI-31).

    Used by: the Temporal worker, after the post-call steps.
    """

    require_body_matches_path(request, payload.organisation_id)
    return await index_interaction(
        interaction_id=payload.interaction_id,
        organisation_id=payload.organisation_id,
    )


@router.post("/plans/outline", response={200: dict})
async def plan_outline(request, payload: PlanWorkIn):
    """The steps an approved plan runs, in order (ASK-PLAN-20).

    Used by: the Temporal worker's plan workflow.
    """

    require_body_matches_path(request, payload.organisation_id)
    return await execution.outline(payload.plan_id)


@router.post("/plans/run-step", response={200: dict})
async def plan_run_step(request, payload: PlanWorkIn):
    """Run one step of an approved plan.

    Used by: the Temporal worker. Progress shows on the plan card in Ask Kora.
    """

    require_body_matches_path(request, payload.organisation_id)
    return await execution.run_step(payload.plan_id, payload.index or 0)


@router.post("/plans/finish", response={200: dict})
async def plan_finish(request, payload: PlanWorkIn):
    """Close a plan once its last step has run, and work out its final status.

    Used by: the Temporal worker. Shown on the plan card in Ask Kora.
    """

    require_body_matches_path(request, payload.organisation_id)
    return await execution.finish(payload.plan_id)


@router.post("/insights/build", response={200: dict})
async def insight_build(request, payload: InsightWorkIn):
    """Build one organisation's digest for one day (ASK-DI-01).

    Used by: the Temporal worker, once a day.
    """

    require_body_matches_path(request, payload.organisation_id)
    return await insights.internal_build(
        payload.organisation_id, payload.date, payload.force
    )


@router.post("/insights/deliver", response={200: dict})
async def insight_deliver(request, payload: InsightWorkIn):
    """Send a day's digest to the people who chose to get it.

    Used by: the Temporal worker, after the digest is built.
    """

    require_body_matches_path(request, payload.organisation_id)
    return await insights.internal_deliver(payload.organisation_id, payload.date)
