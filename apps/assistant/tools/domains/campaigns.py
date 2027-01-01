"""Outbound campaign tools (AK09): the list and a campaign's numbers."""

from typing import Literal
from uuid import UUID

from django.http import Http404
from pydantic import BaseModel, Field

from apps.assistant.tools.registry import assistant_tool
from apps.assistant.tools.spec import ToolContext
from apps.campaigns.services.board import (
    CampaignMetricsService,
    GetCampaignService,
    ListCampaignsService,
)
from apps.campaigns.services.overview import insights
from apps.common.exceptions import NotFoundError
from apps.common.permissions import Permission

VIEWS = "apps.campaigns.views.campaigns"
COUNTS = ("dialed", "connected", "completed", "failed", "abandoned", "opted_out")


class ListArgs(BaseModel):
    status: (
        Literal[
            "draft",
            "pending_approval",
            "approved",
            "running",
            "paused",
            "completed",
            "cancelled",
        ]
        | None
    ) = Field(None, description="Only campaigns in this state.")


@assistant_tool(
    name="list_campaigns",
    domain="campaigns",
    label="Looking up campaigns",
    description="The organisation's outbound campaigns with their state and purpose.",
    permission=Permission.CAMPAIGNS_READ,
    args_model=ListArgs,
    examples=(
        "Which campaigns are running?",
        "List our outbound campaigns",
        "Do we have any draft campaigns?",
    ),
    mirrors=f"{VIEWS}.list_campaigns",
)
async def list_campaigns(ctx: ToolContext, args: ListArgs) -> dict:
    campaigns = await ListCampaignsService(
        organisation_id=ctx.organisation_id, status=args.status
    ).process()
    return {
        "items": [
            {
                "id": str(campaign.id),
                "name": campaign.name,
                "status": campaign.status,
                "purpose": campaign.purpose,
                "scheduled_start": campaign.scheduled_start,
                "created_at": campaign.created_at,
            }
            for campaign in campaigns[:50]
        ]
    }


class StatsArgs(BaseModel):
    campaign_id: UUID = Field(
        description="An id from list_campaigns or resolve_campaign."
    )


def rate(part: int, whole: int) -> float | None:
    return None if not whole else round(part / whole * 100, 1)


@assistant_tool(
    name="campaign_stats",
    domain="campaigns",
    label="Checking the campaign's numbers",
    description=(
        "One campaign's totals: calls dialled, connected, completed, failed, "
        "abandoned and opted out, with the connect rate, and day by day."
    ),
    permission=Permission.CAMPAIGNS_READ,
    args_model=StatsArgs,
    examples=(
        "How is the renewals campaign doing?",
        "What's the connect rate on the March promo?",
        "How many people opted out of this campaign?",
    ),
    mirrors=f"{VIEWS}.get_metrics",
)
async def campaign_stats(ctx: ToolContext, args: StatsArgs) -> dict:
    try:
        campaign = await GetCampaignService(
            organisation_id=ctx.organisation_id, campaign_id=args.campaign_id
        ).process()
        metrics = await CampaignMetricsService(
            organisation_id=ctx.organisation_id, campaign_id=args.campaign_id
        ).process()
    except Http404:
        raise NotFoundError("Campaign not found.") from None

    totals = {
        name: sum(getattr(row, f"{name}_count") for row in metrics) for name in COUNTS
    }
    return {
        "id": str(campaign.id),
        "name": campaign.name,
        "status": campaign.status,
        "totals": totals,
        "connect_rate": rate(totals["connected"], totals["dialed"]),
        "items": [
            {"day": row.period_start}
            | {name: getattr(row, f"{name}_count") for name in COUNTS}
            for row in metrics[:31]
        ],
    }


@assistant_tool(
    name="campaign_funnel",
    domain="campaigns",
    label="Checking the campaign funnel",
    description=(
        "Where a campaign's contacts are: how many were queued, reached, "
        "completed or dropped out, step by step."
    ),
    permission=Permission.CAMPAIGNS_READ,
    args_model=StatsArgs,
    examples=(
        "Where are people dropping off in the renewals campaign?",
        "How many contacts are still waiting to be called?",
        "Show the funnel for this campaign",
    ),
    mirrors=f"{VIEWS}.get_funnel",
)
async def campaign_funnel(ctx: ToolContext, args: StatsArgs) -> dict:
    return await insights.campaign_funnel(
        organisation_id=ctx.organisation_id, campaign_id=args.campaign_id
    )
