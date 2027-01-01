"""Write tools on outbound campaigns (AK08): pause and resume.

Each undoes the other. The model's call only proposes a plan step; the
change runs after the user approves the plan.
"""

from uuid import UUID

from django.http import Http404
from pydantic import BaseModel, Field

from apps.assistant.tools import effects
from apps.assistant.tools.registry import assistant_tool, register_write_tool
from apps.assistant.tools.spec import Preview, StepBlocked, ToolContext, WriteContract
from apps.common.exceptions import KoraError
from apps.common.permissions import Permission

RUNNING = "running"
PAUSED = "paused"


class PauseArgs(BaseModel):
    campaign_id: UUID = Field(description="The campaign: an id from resolve_campaign.")
    reason: str = Field(
        default="",
        max_length=200,
        title="Reason",
        description="Why it's paused, for the campaign's history.",
    )


class ResumeArgs(BaseModel):
    campaign_id: UUID = Field(description="The campaign: an id from resolve_campaign.")


class CampaignNameArgs(BaseModel):
    name: str = Field(
        min_length=2, max_length=100, description="All or part of the name."
    )


@assistant_tool(
    name="resolve_campaign",
    domain="campaigns_write",
    label="Finding the campaign",
    description="Find outbound campaigns by name, to get the id other tools take.",
    permission=Permission.CAMPAIGNS_READ,
    args_model=CampaignNameArgs,
    examples=("Pause the renewals campaign", "Find the March promo campaign"),
)
async def resolve_campaign(ctx: ToolContext, args: CampaignNameArgs) -> dict:
    from apps.campaigns.models import OutboundCampaign

    rows = OutboundCampaign.objects.filter(
        organisation_id=ctx.organisation_id, name__icontains=args.name
    ).values("id", "name", "status")[:10]
    return {
        "items": [
            {"id": str(row["id"]), "name": row["name"], "status": row["status"]}
            async for row in rows
        ]
    }


async def _campaign(ctx: ToolContext, campaign_id: UUID):
    from apps.campaigns.services.board import GetCampaignService

    try:
        return await GetCampaignService(
            organisation_id=ctx.organisation_id, campaign_id=campaign_id
        ).process()
    except Http404, KoraError:
        raise StepBlocked("That campaign isn't in your organisation.") from None


async def pause_preview(ctx: ToolContext, args: PauseArgs) -> Preview:
    campaign = await _campaign(ctx, args.campaign_id)
    if campaign.status != RUNNING:
        raise StepBlocked(f"{campaign.name} isn't running (it's {campaign.status}).")

    return Preview(
        description=f"Pause the {campaign.name} campaign",
        before=RUNNING,
        after=PAUSED,
    )


async def resume_preview(ctx: ToolContext, args: ResumeArgs) -> Preview:
    campaign = await _campaign(ctx, args.campaign_id)
    if campaign.status != PAUSED:
        raise StepBlocked(f"{campaign.name} isn't paused (it's {campaign.status}).")

    return Preview(
        description=f"Resume the {campaign.name} campaign",
        before=PAUSED,
        after=RUNNING,
    )


async def campaign_observe(ctx: ToolContext, args, key: str):
    return await effects.recorded(ctx, key)


async def pause_execute(ctx: ToolContext, args: PauseArgs, key: str) -> dict:
    from apps.campaigns.services.board import PauseCampaignService

    try:
        campaign = await PauseCampaignService(
            organisation_id=ctx.organisation_id,
            campaign_id=args.campaign_id,
            reason=args.reason or "Paused via Ask Kora",
        ).process()
    except (Http404, KoraError) as error:
        raise StepBlocked(
            getattr(error, "message", "") or "Couldn't pause it."
        ) from None

    result = {"campaign_id": str(args.campaign_id), "status": campaign.status}
    return await effects.record(ctx, key, "pause_campaign", result)


async def resume_execute(ctx: ToolContext, args: ResumeArgs, key: str) -> dict:
    from apps.campaigns.services.board import ResumeCampaignService

    try:
        campaign = await ResumeCampaignService(
            organisation_id=ctx.organisation_id, campaign_id=args.campaign_id
        ).process()
    except (Http404, KoraError) as error:
        raise StepBlocked(
            getattr(error, "message", "") or "Couldn't resume it."
        ) from None

    result = {"campaign_id": str(args.campaign_id), "status": campaign.status}
    return await effects.record(ctx, key, "resume_campaign", result)


def pause_inverse(args: PauseArgs, result: dict):
    return {"tool": "resume_campaign", "args": {"campaign_id": str(args.campaign_id)}}


def resume_inverse(args: ResumeArgs, result: dict):
    return {"tool": "pause_campaign", "args": {"campaign_id": str(args.campaign_id)}}


register_write_tool(
    name="pause_campaign",
    domain="campaigns_write",
    label="Pausing the campaign",
    description="Pause a running outbound campaign. Proposes a plan step.",
    permission=Permission.CAMPAIGNS_RUN,
    args_model=PauseArgs,
    examples=("Pause the renewals campaign", "Stop dialling the March promo"),
    mirrors="apps.campaigns.views.campaigns.pause_campaign",
    write=WriteContract(
        dry_run=pause_preview,
        execute=pause_execute,
        observe=campaign_observe,
        editable_fields=("reason",),
        inverse=pause_inverse,
    ),
)

register_write_tool(
    name="resume_campaign",
    domain="campaigns_write",
    label="Resuming the campaign",
    description="Resume a paused outbound campaign. Proposes a plan step.",
    permission=Permission.CAMPAIGNS_RUN,
    args_model=ResumeArgs,
    examples=("Resume the renewals campaign", "Start dialling the March promo again"),
    mirrors="apps.campaigns.views.campaigns.resume_campaign",
    write=WriteContract(
        dry_run=resume_preview,
        execute=resume_execute,
        observe=campaign_observe,
        inverse=resume_inverse,
    ),
)
