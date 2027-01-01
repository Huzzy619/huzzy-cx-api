"""Core tools, offered with every data question (ASK-TOOL-11): the time, what
the user can see, and turning names into ids."""

from zoneinfo import ZoneInfo

from django.utils import timezone
from pydantic import BaseModel, Field

from apps.assistant.tools.access import access
from apps.assistant.tools.domains.routing import queue_row
from apps.assistant.tools.domains.workforce import agent_row, my_profile, team_of
from apps.assistant.tools.registry import assistant_tool, permitted
from apps.assistant.tools.spec import NoArgs, Redaction, ToolContext
from apps.common.permissions import Permission
from apps.contact_centres.services.queues import ListOrganisationQueuesService
from apps.workforce.services.roster import FindAgentsService


@assistant_tool(
    name="get_current_time",
    domain="core",
    label="Checking the time",
    description="The current date, time and weekday in the user's time zone.",
    permission=None,
    # Ask Kora is told the time with every question (``notes.py``); this is for
    # apps that connect over MCP.
    examples=("What's the date today?", "What day of the week is it?"),
)
async def get_current_time(ctx: ToolContext, args: NoArgs) -> dict:
    now = timezone.now().astimezone(ZoneInfo(ctx.timezone or "UTC"))
    return {
        "now": now.isoformat(timespec="minutes"),
        "weekday": now.strftime("%A"),
        "timezone": ctx.timezone,
    }


@assistant_tool(
    name="list_my_access",
    domain="core",
    label="Checking your access",
    description=(
        "What this user can ask Ask Kora about, what they see only for their "
        "own records, and what they have no access to."
    ),
    permission=None,
    core=True,
    examples=("What can you see?", "What can I ask you about?"),
)
async def list_my_access(ctx: ToolContext, args: NoArgs) -> dict:
    return access(permitted(ctx.principal)) | {"role": ctx.principal.role}


class NameArgs(BaseModel):
    name: str = Field(
        min_length=2, max_length=100, description="All or part of the name."
    )


@assistant_tool(
    name="resolve_person",
    domain="core",
    label="Finding the person",
    description=(
        "Find agents by name, to get the id other tools take. Matches part "
        "of a name; returns up to 10."
    ),
    permission=Permission.WORKFORCE_READ,
    own_permission=Permission.WORKFORCE_READ,
    redaction=Redaction.RECORDS,
    args_model=NameArgs,
    core=True,
    examples=("How is Ada doing?", "Find the agent called Tunde"),
)
async def resolve_person(ctx: ToolContext, args: NameArgs) -> dict:
    """Find people by name. Someone limited to their own work finds only their team."""

    agents = await FindAgentsService(ctx.organisation_id, args.name).process()

    if ctx.own:
        me = await my_profile(ctx)
        team_id = team_of(me) if me else None
        agents = [
            agent
            for agent in agents
            if (me is not None and agent.id == me.id)
            or (team_id is not None and team_of(agent) == team_id)
        ]

    return {"items": [agent_row(agent) for agent in agents]}


@assistant_tool(
    name="resolve_queue",
    domain="core",
    label="Finding the queue",
    description="Find queues by name, to get the id other tools take.",
    permission=Permission.ROUTING_READ,
    args_model=NameArgs,
    core=True,
    examples=("How is the billing queue set up?", "Find the sales queue"),
)
async def resolve_queue(ctx: ToolContext, args: NameArgs) -> dict:
    queues = await ListOrganisationQueuesService(
        ctx.organisation_id, name=args.name
    ).process()
    return {"items": [queue_row(queue) for queue in queues[:10]]}
