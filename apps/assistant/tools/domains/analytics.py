"""Analytics tools: the S27 figures, by the same definitions as Reports.

Organisation-wide for roles with ``analytics:read``. Agents get their own
figures (conversations they took) through ``interactions:read``. Voice-agent
breakdowns also need ``voice_agents:read``.
"""

from enum import StrEnum
from uuid import UUID

from pydantic import Field

from apps.assistant.tools.ability_names import ability_names
from apps.assistant.tools.freshness import freshness
from apps.assistant.tools.periods import PeriodArgs, describe, resolve
from apps.assistant.tools.registry import assistant_tool
from apps.assistant.tools.spec import ToolContext
from apps.common.exceptions import PermissionDeniedError
from apps.common.permissions import Permission
from apps.interactions.analytics import breakdown, metrics

ANALYTICS_VIEWS = "apps.interactions.views.analytics"
RATES_NOTE = "Rates are percentages (0-100); None means nothing finished."


class FigureArgs(PeriodArgs):
    include_simulations: bool = Field(
        False,
        description=(
            "Also count simulated test calls, like Reports' 'Include "
            "simulations'. Set it when the user asks for simulations or what "
            "you remember about them says to include them."
        ),
    )


def _flags(ctx: ToolContext, args: FigureArgs | None = None) -> dict:
    flags = {"include_simulation": True} if args and args.include_simulations else {}

    if not ctx.own:
        return flags
    if not ctx.membership_id:
        raise PermissionDeniedError("Own figures need a membership.")

    return flags | {"handled_by_membership_id": ctx.membership_id}


class SummaryArgs(FigureArgs):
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
    flags = _flags(ctx, args)
    current = await metrics.summary(ctx.organisation_id, frm, to, **flags)
    body: dict = describe(frm, to) | {"current": current}

    if args.compare_previous:
        span = to - frm
        previous = await metrics.summary(ctx.organisation_id, frm - span, frm, **flags)
        body |= {"previous": previous, "delta": metrics.delta(current, previous)}

    return body


class SeriesArgs(FigureArgs):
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
        ctx.organisation_id, frm, to, buckets=args.buckets, **_flags(ctx, args)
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
    args_model=FigureArgs,
    examples=(
        "Why are calls being escalated?",
        "What are the top escalation reasons this month?",
        "What made customers ask for a human yesterday?",
    ),
    mirrors=f"{ANALYTICS_VIEWS}.get_escalation_reasons",
)
async def analytics_escalation_reasons(ctx: ToolContext, args: FigureArgs) -> dict:
    frm, to = resolve(args, ctx.timezone)
    items = await metrics.escalation_reasons(
        ctx.organisation_id, frm, to, **_flags(ctx, args)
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
    name_of = await ability_names(ctx.organisation_id)
    named = [item | {"tool": name_of(item["tool"])} for item in items]

    return describe(frm, to) | {"items": named}


class Metric(StrEnum):
    """The metrics Kora can compute, by the Reports definitions (INS-50-59)."""

    CONVERSATIONS = "conversations"
    AI_RESOLVED_RATE = "ai_resolved_rate"
    ESCALATED_RATE = "escalated_rate"
    ABANDONED_RATE = "abandoned_rate"
    HUMAN_RESOLVED_RATE = "human_resolved_rate"
    AVG_HANDLE_SECONDS = "avg_handle_seconds"
    QUALITY_SCORE = "quality_score"


# What people ask about that the platform doesn't compute (ASK-CI-22).
NOT_COMPUTED = (
    "CSAT, NPS, occupancy and credits per conversation are not computed; "
    "say so instead of estimating them. Sentiment is AI-judged from the "
    "conversation, not reported by customers."
)
MAX_GROUPS = 20
# Days and hours come in time order, so a cut would lose the latest ones.
MAX_TIMES = 62


class MetricsQueryArgs(FigureArgs):
    metrics: list[Metric] = Field(
        default_factory=lambda: [Metric.CONVERSATIONS, Metric.ESCALATED_RATE],
        min_length=1,
        max_length=len(Metric),
        description="Every metric the answer needs, in one call.",
    )
    compare_previous: bool = Field(
        False, description="Also the previous range of the same length."
    )
    group_by: breakdown.GroupBy | None = Field(
        None,
        description=(
            "Split by one dimension. sentiment is AI-judged; hour is the hour "
            "of day across the range."
        ),
    )
    channel: str | None = Field(None, description="Only this channel, e.g. voice.")
    queue_id: UUID | None = Field(None, description="Only this queue.")
    voice_agent_id: UUID | None = Field(None, description="Only this AI agent.")


def _pick(figures: dict, wanted: list[Metric]) -> dict:
    return {metric.value: figures.get(metric.value) for metric in wanted}


@assistant_tool(
    name="metrics_query",
    domain="analytics",
    label="Working out the figures",
    description=(
        "Any headline metric for a date range, optionally compared with the "
        "previous range and split by channel, outcome, queue, AI agent, agent "
        "version, escalation reason, issue category, intent, sentiment, hour "
        "or day, and filtered by channel, queue or AI agent. Same definitions "
        "as Reports. Use it to confirm and break down a change. "
        + RATES_NOTE
        + " "
        + NOT_COMPUTED
    ),
    permission=Permission.ANALYTICS_READ,
    own_permission=Permission.INTERACTIONS_READ,
    args_model=MetricsQueryArgs,
    examples=(
        "Why did escalations jump on Tuesday?",
        "Escalation rate by queue last month",
        "Which issue categories grew this week compared with last week?",
        "What are customers complaining about most?",
        "How does handle time vary by hour of day?",
        "What share of conversations had negative sentiment?",
        "AI resolution by channel this month",
    ),
    mirrors=f"{ANALYTICS_VIEWS}.get_summary",
)
async def metrics_query(ctx: ToolContext, args: MetricsQueryArgs) -> dict:
    """Metrics for a period, optionally compared with the period before or grouped.

    The earlier period has the same length and ends where this one starts. Long
    groupings are cut: time keeps the latest, other groups the first.
    """

    frm, to = resolve(args, ctx.timezone)

    flags = _flags(ctx, args) | {
        key: value
        for key, value in (
            ("channel", args.channel),
            ("queue_id", args.queue_id),
            ("voice_agent_id", args.voice_agent_id),
        )
        if value
    }

    current = await metrics.summary(ctx.organisation_id, frm, to, **flags)
    body: dict = describe(frm, to) | {
        "metrics": [metric.value for metric in args.metrics],
        "current": _pick(current, args.metrics),
    }

    if args.compare_previous:
        span = to - frm
        previous = await metrics.summary(ctx.organisation_id, frm - span, frm, **flags)
        body["previous"] = _pick(previous, args.metrics)
        body["delta"] = _pick(metrics.delta(current, previous), args.metrics)

    if args.group_by:
        groups = await breakdown.grouped(
            ctx.organisation_id,
            frm,
            to,
            group_by=args.group_by.value,
            timezone=ctx.timezone,
            **flags,
        )

        timed = args.group_by in breakdown.TIME_ORDERED
        shown = groups[-MAX_TIMES:] if timed else groups[:MAX_GROUPS]
        body["group_by"] = args.group_by.value
        body["groups"] = [
            {"key": group["key"], "label": group["label"]}
            | {"conversations": group["conversations"]}
            | _pick(group, args.metrics)
            for group in shown
        ]

        body["group_count"] = len(groups)

        if args.group_by == breakdown.GroupBy.DAY:
            body["days_not_listed"] = "had no conversations; a chart shows them as 0"

    body["freshness"] = await freshness(ctx.organisation_id, frm, to, **flags)
    return body
