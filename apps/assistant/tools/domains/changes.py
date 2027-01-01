"""What changed in the organisation (ASK-CI-24).

Root-cause answers check whether something changed when a metric moved: an
AI agent or workflow published, a campaign approved, started, finished or
cancelled. Each kind is listed only to users who can read it. Queue settings
and staffing have no change history yet, so the result says so rather than
implying nothing changed.
"""

from apps.assistant.tools.periods import Period, PeriodArgs, describe, resolve
from apps.assistant.tools.registry import assistant_tool
from apps.assistant.tools.spec import ToolContext
from apps.common.permissions import Permission

MAX_EVENTS = 50
NOT_TRACKED = "Queue setting and staffing changes are not recorded yet."


class ChangeArgs(PeriodArgs):
    period: Period = Period.LAST_7_DAYS


async def _agent_publishes(ctx: ToolContext, frm, to) -> list[dict]:
    from apps.voice_agents.models import VoiceAgentVersion

    return [
        {
            "at": version.published_at,
            "kind": "ai_agent_published",
            "title": f"{version.voice_agent.name} version {version.version} published",
            "ref": {"type": "voice_agent", "id": str(version.voice_agent_id)},
        }
        async for version in VoiceAgentVersion.objects.filter(
            voice_agent__organisation_id=ctx.organisation_id,
            published_at__gte=frm,
            published_at__lt=to,
        ).select_related("voice_agent")
    ]


async def _workflow_publishes(ctx: ToolContext, frm, to) -> list[dict]:
    from apps.workflows.models import WorkflowDefinitionVersion

    return [
        {
            "at": version.published_at,
            "kind": "workflow_published",
            "title": (
                f"{version.definition.name} version {version.version_int} published"
            ),
            "ref": None,
        }
        async for version in WorkflowDefinitionVersion.objects.filter(
            definition__organisation_id=ctx.organisation_id,
            published_at__gte=frm,
            published_at__lt=to,
        ).select_related("definition")
    ]


CAMPAIGN_MOMENTS = (
    ("approved_at", "campaign_approved", "approved"),
    ("run_started_at", "campaign_started", "started dialling"),
    ("run_finished_at", "campaign_finished", "finished"),
    ("cancelled_at", "campaign_cancelled", "cancelled"),
)


async def _campaigns(ctx: ToolContext, frm, to) -> list[dict]:
    from django.db.models import Q

    from apps.campaigns.models import OutboundCampaign

    in_range = Q()
    for field, _, _ in CAMPAIGN_MOMENTS:
        in_range |= Q(**{f"{field}__gte": frm, f"{field}__lt": to})

    events = []
    async for campaign in OutboundCampaign.objects.filter(
        in_range, organisation_id=ctx.organisation_id
    ):
        for field, kind, verb in CAMPAIGN_MOMENTS:
            at = getattr(campaign, field)
            if at and frm <= at < to:
                events.append(
                    {
                        "at": at,
                        "kind": kind,
                        "title": f"Campaign {campaign.name} {verb}",
                        "ref": {"type": "campaign", "id": str(campaign.id)},
                    }
                )

    return events


@assistant_tool(
    name="change_events",
    domain="changes",
    label="Checking what changed",
    description=(
        "Things that changed in the organisation in a date range, oldest "
        "first: AI agent and workflow publishes, and campaigns approved, "
        "started, finished or cancelled. Use it to find what coincided with "
        "a change in a metric."
    ),
    permission=Permission.ANALYTICS_READ,
    args_model=ChangeArgs,
    examples=(
        "Did anything change on Tuesday?",
        "What was published this week?",
        "Did a new agent version go live before escalations went up?",
        "Which campaigns started last week?",
    ),
)
async def change_events(ctx: ToolContext, args: ChangeArgs) -> dict:
    frm, to = resolve(args, ctx.timezone)
    can = ctx.principal.has_permission
    events: list[dict] = []

    if can(Permission.VOICE_AGENTS_READ):
        events += await _agent_publishes(ctx, frm, to)
    if can(Permission.WORKFLOWS_READ):
        events += await _workflow_publishes(ctx, frm, to)
    if can(Permission.CAMPAIGNS_READ):
        events += await _campaigns(ctx, frm, to)

    events.sort(key=lambda event: event["at"])

    return describe(frm, to) | {
        "items": events[:MAX_EVENTS],
        "total": len(events),
        "not_tracked": NOT_TRACKED,
    }
