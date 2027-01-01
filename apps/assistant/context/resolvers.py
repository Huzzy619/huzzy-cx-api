"""Turn a page's record ids into facts for the model, re-checking access
(ASK-CTX-20, 21, 40).

Each resolver uses the same rules as Ask Kora's tools (which use the page
services), so the page context can never show Kora more than its tools
could. A record the user can't see raises ``Denied``; the client can point
only at ids the user could open anyway.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from uuid import UUID

from apps.assistant.tools import registry
from apps.assistant.tools.spec import ToolContext
from apps.common.permissions import Permission
from apps.common.security import SecurityContext

logger = logging.getLogger(__name__)


class Denied(Exception):
    """The record doesn't exist or this user can't see it."""


@dataclass
class Facts:
    # Short words for the "Now looking at" line, e.g. "Call with Ada O.".
    label: str
    lines: list[str] = field(default_factory=list)
    # The tools most useful for questions about this record.
    tools: list[str] = field(default_factory=list)


Resolver = Callable[[SecurityContext, UUID, str], Awaitable[Facts]]


def tool_context(principal: SecurityContext, tool: str, zone: str) -> ToolContext:
    """The context the tool would run with, or ``Denied`` if it's hidden."""

    item = registry.permitted(principal).get(tool)
    if item is None:
        raise Denied

    return ToolContext(principal, item.scope, zone)


def short_name(name: str | None) -> str:
    """ "Adaeze Okafor" → "Adaeze O." for labels."""

    parts = (name or "").split()
    if len(parts) < 2:
        return parts[0] if parts else ""

    return f"{parts[0]} {parts[-1][0]}."


async def interaction(principal: SecurityContext, record_id: UUID, zone: str) -> Facts:
    """Facts about the conversation on screen, with its AI summary when allowed.

    Someone may be able to see the conversation but not its summary. In that case
    the summary line is left out.
    """

    from apps.assistant.tools.domains.interactions import (
        InteractionArgs,
        get_interaction,
        get_interaction_summary,
    )

    args = InteractionArgs(interaction_id=record_id)
    row = await get_interaction(tool_context(principal, "get_interaction", zone), args)
    channel = "Call" if row["channel"] == "voice" else row["channel"].capitalize()
    label = f"{channel} with {short_name(row['customer'])}".strip()
    if label.endswith("with"):
        label = channel

    lines = [
        f"Interaction {row['id']}: {row['channel']}, {row['direction']}, "
        f"{row['status']}, queue {row['queue'] or 'none'}, customer "
        f"{row['customer'] or 'unknown'}, started {row['started_at']}, "
        f"ended {row['ended_at'] or 'not yet'}, disposition "
        f"{row['disposition'] or 'none'}."
    ]

    try:
        summary = await get_interaction_summary(
            tool_context(principal, "get_interaction_summary", zone), args
        )
        if summary.get("executive_summary"):
            lines.append(f"AI summary: {summary['executive_summary']}")
    except Denied:
        pass

    tools = ["get_interaction_summary", "get_transcript", "get_quality_evaluation"]
    return Facts(label, lines, tools)


async def customer(principal: SecurityContext, record_id: UUID, zone: str) -> Facts:
    from django.http import Http404

    from apps.customers.services.customers import GetCustomerService

    if not principal.has_permission(Permission.INTERACTIONS_READ):
        raise Denied

    try:
        row = await GetCustomerService(
            organisation_id=principal.organisation_id, customer_id=record_id
        ).process()
    except Http404 as error:
        raise Denied from error

    reference = (
        f", reference {row.external_reference}" if row.external_reference else ""
    )
    return Facts(
        f"Customer {short_name(row.display_name)}",
        [f"Customer {row.id}: {row.display_name or 'no name'}{reference}."],
        ["search_interactions"],
    )


async def queue(principal: SecurityContext, record_id: UUID, zone: str) -> Facts:
    from apps.assistant.tools.domains.routing import QueueArgs, queue_config

    row = await queue_config(
        tool_context(principal, "queue_config", zone), QueueArgs(queue_id=record_id)
    )
    skills = ", ".join(item["skill"] for item in row["required_skills"]) or "none"
    overflow = row["overflow_queue"] or row["overflow_action"]

    return Facts(
        f"Queue {row['name']}",
        [
            f"Queue {row['id']}: {row['name']} in {row['contact_centre']}, "
            f"{row['routing_strategy']} routing, overflow after "
            f"{row['max_wait_seconds']} s to {overflow}, "
            f"skills needed: {skills}."
        ],
        ["queue_config", "list_skills"],
    )


async def agent(principal: SecurityContext, record_id: UUID, zone: str) -> Facts:
    from apps.assistant.tools.domains.workforce import AgentArgs, agent_profile

    row = await agent_profile(
        tool_context(principal, "agent_profile", zone), AgentArgs(agent_id=record_id)
    )
    return Facts(
        f"Agent {short_name(row['name'])}",
        [
            f"Agent {row['id']}: {row['name']}, team {row['team'] or 'none'}, "
            f"status {row['status']}."
        ],
        ["agent_profile", "agent_activity_today"],
    )


async def team(principal: SecurityContext, record_id: UUID, zone: str) -> Facts:
    from apps.assistant.tools.domains.workforce import list_teams
    from apps.assistant.tools.spec import NoArgs

    teams = await list_teams(tool_context(principal, "list_teams", zone), NoArgs())
    row = next((t for t in teams["items"] if t["id"] == str(record_id)), None)
    if row is None:
        raise Denied

    return Facts(
        f"Team {row['name']}",
        [
            f"Team {row['id']}: {row['name']}, lead {row['lead'] or 'none'}, "
            f"{row['agents']} agents."
        ],
        ["team_roster"],
    )


async def voice_agent(principal: SecurityContext, record_id: UUID, zone: str) -> Facts:
    from django.http import Http404

    from apps.voice_agents.services.studio.operations import GetStudioAgentService

    if not principal.has_permission(Permission.VOICE_AGENTS_READ):
        raise Denied

    try:
        row = await GetStudioAgentService(
            organisation_id=principal.organisation_id, agent_id=record_id
        ).process()
    except Http404 as error:
        raise Denied from error

    return Facts(
        f"AI agent {row.name}",
        [f"AI voice agent {row.id}: {row.name}, status {row.status}."],
        ["analytics_by_version", "analytics_tool_errors"],
    )


async def campaign(principal: SecurityContext, record_id: UUID, zone: str) -> Facts:
    from django.http import Http404

    from apps.campaigns.services.board import GetCampaignService

    if not principal.has_permission(Permission.CAMPAIGNS_READ):
        raise Denied

    try:
        row = await GetCampaignService(
            organisation_id=principal.organisation_id, campaign_id=record_id
        ).process()
    except Http404 as error:
        raise Denied from error

    return Facts(
        f"Campaign {row.name}",
        [
            f"Outbound campaign {row.id}: {row.name}, status {row.status}, "
            f"purpose {row.purpose}, scheduled {row.scheduled_start or 'not set'} "
            f"to {row.scheduled_end or 'not set'}."
        ],
        [],
    )


async def workflow(principal: SecurityContext, record_id: UUID, zone: str) -> Facts:
    from apps.assistant.tools.domains.workflows import WorkflowArgs, get_workflow

    row = await get_workflow(
        tool_context(principal, "get_workflow", zone),
        WorkflowArgs(workflow_id=record_id),
    )
    stopping = sum(item["stops_publishing"] for item in row["problems"])

    return Facts(
        f"Workflow {row['name']}",
        [
            f"Workflow {record_id}: {row['name']}, shown from its {row['from']}, "
            f"{len(row['steps'])} steps, {stopping} problems stop it being published."
        ],
        ["get_workflow", "update_workflow_draft"],
    )


RESOLVERS: dict[str, Resolver] = {
    "interaction": interaction,
    "customer": customer,
    "queue": queue,
    "agent": agent,
    "team": team,
    "voice_agent": voice_agent,
    "campaign": campaign,
    "workflow": workflow,
}


async def resolve(
    principal: SecurityContext, entity_type: str, entity_id: str, zone: str
) -> Facts | None:
    """Facts for one record; None for a type Ask Kora can't read yet;
    ``Denied`` when the user can't see it or it isn't theirs to see."""

    resolver = RESOLVERS.get(entity_type)
    if resolver is None:
        return None

    try:
        record_id = UUID(entity_id)
    except ValueError as error:
        raise Denied from error

    try:
        return await resolver(principal, record_id, zone)
    except Denied:
        raise
    except Exception as error:
        # Not found, not permitted, or the record vanished all look the same
        # to the user. Anything else is a bug: logged, then treated as denied.
        from django.http import Http404
        from ninja.errors import HttpError

        from apps.common.exceptions import KoraError

        if not isinstance(error, Http404 | HttpError | KoraError):
            logger.warning(
                "Ask Kora could not resolve page context",
                extra={"entity_type": entity_type},
                exc_info=True,
            )

        raise Denied from error
