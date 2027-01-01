"""Workforce tools: teams, rosters, agent profiles and presence today.

Roles that see the whole organisation get every team; agents get their own
team and themselves (01-scope.md §2, "my team roster").
"""

from datetime import datetime, time
from uuid import UUID
from zoneinfo import ZoneInfo

from django.utils import timezone
from pydantic import BaseModel, Field

from apps.assistant.tools.registry import assistant_tool
from apps.assistant.tools.spec import NoArgs, Redaction, ToolContext
from apps.common.exceptions import NotFoundError, ValidationError
from apps.common.permissions import Permission
from apps.workforce.services.roster import (
    AgentActivitySinceService,
    ListTeamsWithCountsService,
    MyAgentProfileService,
    TeamRosterService,
)
from apps.workforce.services.workforce import GetAgentService

VIEWS = "apps.workforce.views.workforce"
WORKFORCE = {
    "permission": Permission.WORKFORCE_READ,
    "own_permission": Permission.WORKFORCE_READ,
}


def team_of(profile):
    """The profile's team id (the foreign key column, without a query)."""

    return getattr(profile, "team_id", None)


def agent_row(profile) -> dict:
    user = getattr(profile.membership, "user", None)
    return {
        "id": str(profile.id),
        "name": user.full_name if user else "",
        "team": profile.team.name if profile.team else None,
        "status": profile.status,
        "languages": profile.supported_languages or [],
        "max_concurrent_voice": profile.max_concurrent_voice,
        "max_concurrent_chats": profile.max_concurrent_chats,
    }


async def my_profile(ctx: ToolContext):
    return await MyAgentProfileService(ctx.organisation_id, ctx.user_id).process()


async def visible_agent(ctx: ToolContext, agent_id: UUID | None):
    """The agent asked about (or the user), if this user may see them."""

    me = await my_profile(ctx)
    if agent_id is None or (me is not None and me.id == agent_id):
        if me is None:
            raise NotFoundError("You don't have an agent profile.")
        return me

    if ctx.own:
        raise NotFoundError("Agent not found.")

    return await GetAgentService(ctx.organisation_id, agent_id).process()


@assistant_tool(
    name="list_teams",
    domain="workforce",
    label="Looking up teams",
    description=(
        "The organisation's teams with their lead and how many agents each has."
    ),
    **WORKFORCE,
    redaction=Redaction.RECORDS,
    examples=(
        "What teams do we have?",
        "Who leads the billing team?",
        "How many agents are in each team?",
    ),
    mirrors=f"{VIEWS}.list_teams",
)
async def list_teams(ctx: ToolContext, args: NoArgs) -> dict:
    teams = await ListTeamsWithCountsService(ctx.organisation_id).process()

    if ctx.own:
        me = await my_profile(ctx)
        teams = [team for team in teams if me is not None and team.id == team_of(me)]

    return {
        "items": [
            {
                "id": str(team.id),
                "name": team.name,
                "lead": team.lead.full_name if team.lead else None,
                "agents": getattr(team, "members", None),
            }
            for team in teams
        ]
    }


class RosterArgs(BaseModel):
    team_id: UUID | None = Field(
        None, description="From list_teams. Leave out for the user's own team."
    )


@assistant_tool(
    name="team_roster",
    domain="workforce",
    label="Looking up the team",
    description=(
        "The agents in a team, with status, languages and how many calls and "
        "chats each can take."
    ),
    **WORKFORCE,
    redaction=Redaction.RECORDS,
    args_model=RosterArgs,
    examples=(
        "Who is on my team?",
        "List the agents in the support team",
        "Which agents speak French?",
    ),
    mirrors=f"{VIEWS}.list_agents",
)
async def team_roster(ctx: ToolContext, args: RosterArgs) -> dict:
    """The people in a team.

    Someone limited to their own work may only see their own team. Another team is
    reported as not found, so its existence is not given away.
    """

    team_id = args.team_id
    if team_id is None or ctx.own:
        me = await my_profile(ctx)
        own_team = team_of(me) if me else None
        if ctx.own and team_id is not None and team_id != own_team:
            raise NotFoundError("Team not found.")

        team_id = own_team

    if team_id is None:
        raise ValidationError("Say which team: you aren't in one.")

    agents = await TeamRosterService(ctx.organisation_id, team_id).process()
    return {"items": [agent_row(agent) for agent in agents]}


class AgentArgs(BaseModel):
    agent_id: UUID | None = Field(
        None, description="From team_roster or resolve_person. Leave out for the user."
    )


@assistant_tool(
    name="agent_profile",
    domain="workforce",
    label="Looking up the agent",
    description="One agent's profile: name, team, status, languages and capacity.",
    **WORKFORCE,
    redaction=Redaction.RECORDS,
    args_model=AgentArgs,
    examples=(
        "What team is Tunde in?",
        "How many chats can I take at once?",
        "What languages does this agent speak?",
    ),
    mirrors=f"{VIEWS}.get_agent",
)
async def agent_profile(ctx: ToolContext, args: AgentArgs) -> dict:
    return agent_row(await visible_agent(ctx, args.agent_id))


@assistant_tool(
    name="agent_activity_today",
    domain="workforce",
    label="Checking presence today",
    description=(
        "An agent's presence today in the user's time zone: their current "
        "state and minutes spent available, busy, away, in after-call work "
        "and offline since midnight."
    ),
    **WORKFORCE,
    redaction=Redaction.RECORDS,
    args_model=AgentArgs,
    examples=(
        "How long have I been available today?",
        "When did Ada go on break?",
        "How much after-call work has this agent done today?",
    ),
)
async def agent_activity_today(ctx: ToolContext, args: AgentArgs) -> dict:
    """Minutes an agent has spent in each state since midnight, in the user's time zone.

    A spell that began yesterday counts only from midnight, and one that is still
    open counts up to now.
    """

    agent = await visible_agent(ctx, args.agent_id)
    now = timezone.now()
    midnight = datetime.combine(
        now.astimezone(ZoneInfo(ctx.timezone or "UTC")).date(),
        time.min,
        tzinfo=ZoneInfo(ctx.timezone or "UTC"),
    )

    spells = await AgentActivitySinceService(
        ctx.organisation_id, agent.id, midnight
    ).process()
    minutes: dict[str, float] = {}
    for spell in spells:
        start = max(spell.started_at, midnight)
        end = spell.ended_at or now
        minutes[spell.state] = (
            minutes.get(spell.state, 0) + (end - start).total_seconds() / 60
        )

    current = next(
        (spell for spell in reversed(spells) if spell.ended_at is None), None
    )
    return {
        "agent": agent_row(agent)["name"],
        "since": midnight.isoformat(),
        "current_state": current.state if current else None,
        "current_since": current.started_at if current else None,
        "minutes_by_state": {state: round(value) for state, value in minutes.items()},
    }
