"""Daily AI insights (AK10). Logic: ``services/personal/insights.py``."""

from datetime import date
from uuid import UUID

from ninja import Router

from apps.assistant.schemas import (
    DailyDigestOut,
    InsightConfigIn,
    InsightConfigOut,
    InsightFeedbackIn,
)
from apps.assistant.services.personal.insights import (
    DailyDigestService,
    GetInsightConfigService,
    InsightFeedbackService,
    PreviewInsightsService,
    RetryInsightsService,
    UpdateInsightConfigService,
)
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["assistant"], auth=UniversalAuthBearer())


@router.get("/insights/config", response=InsightConfigOut)
@require_permission(Permission.INSIGHTS_CONFIGURE)
async def get_insight_config(request):
    """The daily insights setup: whether it is on, who gets it and what it covers.

    Used by: web Settings > Insights.
    """

    return await GetInsightConfigService(principal=request.auth).process()


@router.put("/insights/config", response=InsightConfigOut)
@require_permission(Permission.INSIGHTS_CONFIGURE)
async def update_insight_config(request, payload: InsightConfigIn):
    """Save the daily insights setup.

    Used by: web Settings > Insights.
    """

    return await UpdateInsightConfigService(
        principal=request.auth, values=payload.dict()
    ).process()


@router.get("/insights/daily", response=DailyDigestOut)
@require_permission(Permission.ASSISTANT_USE)
async def daily_insights(request, date: date | None = None):
    """A day's digest (default: the latest), with only the cards you may see.

    Used by: web Reports, daily insights; mobile Home and Reports > Insights.
    """

    return await DailyDigestService(principal=request.auth, day=date).process()


@router.post("/insights/preview", response=DailyDigestOut)
@require_permission(Permission.INSIGHTS_CONFIGURE)
async def preview_insights(request):
    """Build yesterday's digest now without sending it; 3 a day.

    Used by: web Settings > Insights, Preview.
    """

    return await PreviewInsightsService(principal=request.auth).process()


@router.post("/insights/retry", response=DailyDigestOut)
@require_permission(Permission.INSIGHTS_CONFIGURE)
async def retry_insights(request, date: date | None = None):
    """Build a day's digest again after it failed, and send it.

    Used by: web Reports, daily insights.
    """

    return await RetryInsightsService(principal=request.auth, day=date).process()


@router.post("/insights/items/{item_id}/feedback", response=dict)
@require_permission(Permission.ASSISTANT_USE)
async def insight_feedback(request, item_id: UUID, payload: InsightFeedbackIn):
    """Say whether an insight was useful.

    Used by: web Reports and Settings > Insights; mobile Home and Reports >
    Insights.
    """

    return await InsightFeedbackService(
        principal=request.auth,
        item_id=item_id,
        useful=payload.useful,
        reason=payload.reason,
    ).process()
