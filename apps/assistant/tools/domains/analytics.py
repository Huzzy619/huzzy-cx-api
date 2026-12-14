"""Analytics tools: the S27 figures, by the same definitions as Reports.

Organisation-wide for roles with ``analytics:read``. Agents get their own
figures (conversations they took) through ``interactions:read``. Voice-agent
breakdowns also need ``voice_agents:read``.
"""

from uuid import UUID

from pydantic import Field

from apps.assistant.tools.periods import PeriodArgs, describe, resolve
from apps.assistant.tools.registry import assistant_tool
from apps.assistant.tools.spec import ToolContext
from apps.common.exceptions import PermissionDeniedError
from apps.common.permissions import Permission
from apps.interactions.analytics import metrics

ANALYTICS_VIEWS = "apps.interactions.views.analytics"
RATES_NOTE = "Rates are percentages (0-100); None means nothing finished."


def _flags(ctx: ToolContext) -> dict:
    if not ctx.own:
        return {}
    if not ctx.membership_id:
        raise PermissionDeniedError("Own figures need a membership.")
    return {"handled_by_membership_id": ctx.membership_id}


class SummaryArgs(PeriodArgs):
    compare_previous: bool = Field(
        True, description="Also return the previous range of the same length."
    )


@assistant_tool(
    name="analytics_summary",
    domain="analytics",
    label="Checking the figures",
    description=(
        "Headline contact-centre figures for a date range: conversations, AI "
        "resolution, escalation, abandonment and human resolution rates, "
        "average handle time and quality score, with the previous range for "
        "comparison. " + RATES_NOTE
    ),
    permission=Permission.ANALYTICS_READ,
    own_permission=Permission.INTERACTIONS_READ,
    args_model=SummaryArgs,
    examples=(
        "What's the escalation rate this week?",
        "How many conversations did we have yesterday?",
        "What's our average handle time this month?",
        "How is the AI resolution rate compared to last week?",
        "What's the abandonment rate today?",
        "What is our quality score?",
    ),
    mirrors=f"{ANALYTICS_VIEWS}.get_summary",
)
async def analytics_summary(ctx: ToolContext, args: SummaryArgs) -> dict:
    frm, to = resolve(args, ctx.timezone)
    flags = _flags(ctx)
    current = await metrics.summary(ctx.organisation_id, frm, to, **flags)
    body: dict = describe(frm, to) | {"current": current}
    if args.compare_previous:
        span = to - frm
        previous = await metrics.summary(ctx.organisation_id, frm - span, frm, **flags)
        body |= {"previous": previous, "delta": metrics.delta(current, previous)}
    return body


class SeriesArgs(PeriodArgs):
    buckets: int = Field(7, ge=2, le=31, description="How many equal time slices.")


@assistant_tool(
    name="analytics_series",
    domain="analytics",
    label="Checking the trend",
    description=(
        "How AI resolution and escalation rates and conversation counts moved "
        "over a range, in equal time slices, oldest first. " + RATES_NOTE
    ),
    permission=Permission.ANALYTICS_READ,
    own_permission=Permission.INTERACTIONS_READ,
    args_model=SeriesArgs,
    examples=(
        "How has the escalation rate trended over the last 30 days?",
        "Show me conversations per day this week",
        "Is AI resolution getting better day by day?",
    ),
)
async def analytics_series(ctx: ToolContext, args: SeriesArgs) -> dict:
    frm, to = resolve(args, ctx.timezone)
    data = await metrics.series(
        ctx.organisation_id, frm, to, buckets=args.buckets, **_flags(ctx)
    )
    return describe(frm, to) | data


@assistant_tool(
    name="analytics_escalation_reasons",
    domain="analytics",
    label="Checking why conversations escalated",
    description=(
        "Why conversations were escalated to a person, by reason, with counts "
        "and shares, for a date range."
    ),
    permission=Permission.ANALYTICS_READ,
    own_permission=Permission.INTERACTIONS_READ,
    args_model=PeriodArgs,
    examples=(
        "Why are calls being escalated?",
        "What are the top escalation reasons this month?",
        "What made customers ask for a human yesterday?",
    ),
    mirrors=f"{ANALYTICS_VIEWS}.get_escalation_reasons",
)
async def analytics_escalation_reasons(ctx: ToolContext, args: PeriodArgs) -> dict:
    frm, to = resolve(args, ctx.timezone)
    items = await metrics.escalation_reasons(
        ctx.organisation_id, frm, to, **_flags(ctx)
    )
    return describe(frm, to) | {"items": items}


@assistant_tool(
    name="analytics_by_agent",
    domain="analytics",
    label="Comparing AI agents",
    description=(
        "Figures per AI voice agent for a date range: conversations, AI "
        "resolution and escalation rates. Gives each agent's id and name. " + RATES_NOTE
    ),
    permission=Permission.ANALYTICS_READ,
    also_requires=(Permission.VOICE_AGENTS_READ,),
    args_model=PeriodArgs,
    examples=(
        "Which AI agent escalates the most?",
        "Compare our voice agents this week",
        "How is each AI agent performing?",
    ),
    mirrors=f"{ANALYTICS_VIEWS}.get_agents",
)
async def analytics_by_agent(ctx: ToolContext, args: PeriodArgs) -> dict:
    frm, to = resolve(args, ctx.timezone)
    items = await metrics.by_agent(ctx.organisation_id, frm, to)
    return describe(frm, to) | {"items": items}


class VoiceAgentArgs(PeriodArgs):
    voice_agent_id: UUID = Field(
        description="The AI voice agent, from analytics_by_agent."
    )


@assistant_tool(
    name="analytics_by_version",
    domain="analytics",
    label="Comparing agent versions",
    description=(
        "One AI voice agent's figures split by the version that handled each "
        "conversation, newest version first. " + RATES_NOTE
    ),
    permission=Permission.ANALYTICS_READ,
    also_requires=(Permission.VOICE_AGENTS_READ,),
    args_model=VoiceAgentArgs,
    examples=(
        "Did the new version of the billing agent do better than the old one?",
        "Compare versions of this voice agent",
    ),
    mirrors=f"{ANALYTICS_VIEWS}.get_agent_performance",
)
async def analytics_by_version(ctx: ToolContext, args: VoiceAgentArgs) -> dict:
    frm, to = resolve(args, ctx.timezone)
    items = await metrics.by_version(
        ctx.organisation_id, frm, to, voice_agent_id=args.voice_agent_id
    )
    return describe(frm, to) | {"items": items}


@assistant_tool(
    name="analytics_tool_errors",
    domain="analytics",
    label="Checking agent tool errors",
    description=(
        "How often an AI voice agent's tools (lookups and actions it runs "
        "during calls) were called and failed, by tool."
    ),
    permission=Permission.ANALYTICS_READ,
    also_requires=(Permission.VOICE_AGENTS_READ,),
    args_model=VoiceAgentArgs,
    examples=(
        "Which tools are failing for the support agent?",
        "What's the tool error rate for this voice agent?",
    ),
    mirrors=f"{ANALYTICS_VIEWS}.get_agent_performance",
)
async def analytics_tool_errors(ctx: ToolContext, args: VoiceAgentArgs) -> dict:
    frm, to = resolve(args, ctx.timezone)
    items = await metrics.tool_errors(
        ctx.organisation_id, frm, to, voice_agent_id=args.voice_agent_id
    )
    return describe(frm, to) | {"items": items}
