"""Voice agent tools (AK09): the organisation's AI agents, their versions and
test-suite results. How a version performs on live calls is
``analytics_by_version``."""

from uuid import UUID

from django.http import Http404
from pydantic import BaseModel, Field

from apps.activation.services import templates
from apps.assistant.tools.ability_names import ability_names
from apps.assistant.tools.registry import assistant_tool
from apps.assistant.tools.spec import NoArgs, ToolContext
from apps.common.exceptions import NotFoundError
from apps.common.permissions import Permission
from apps.voice_agents.services.control import (
    GetVoiceAgentService,
    ListVoiceAgentsService,
)
from apps.voice_agents.services.studio import drafts as studio
from apps.voice_agents.services.studio.operations import ListSuiteRunsService

STUDIO = "apps.voice_agents.views.studio"
VOICE_AGENTS = {"permission": Permission.VOICE_AGENTS_READ}


async def voice_agent(ctx: ToolContext, agent_id: UUID):
    try:
        return await GetVoiceAgentService(
            organisation_id=ctx.organisation_id, agent_id=agent_id
        ).process()
    except Http404:
        raise NotFoundError("AI agent not found.") from None


@assistant_tool(
    name="list_voice_agents",
    domain="voice_agents",
    label="Looking up AI agents",
    description="The organisation's AI agents, their state and live version.",
    **VOICE_AGENTS,
    examples=(
        "Which AI agents do we have?",
        "Which version of the support agent is live?",
        "List our voice agents",
    ),
    mirrors="apps.voice_agents.views.agents.list_agents",
)
async def list_voice_agents(ctx: ToolContext, args: NoArgs) -> dict:
    agents = await ListVoiceAgentsService(organisation_id=ctx.organisation_id).process()
    return {
        "items": [
            {
                "id": str(agent.id),
                "name": agent.name,
                "status": agent.status,
                "active_version_id": (
                    str(agent.active_version_id) if agent.active_version_id else None
                ),
            }
            for agent in agents
        ]
    }


class TemplatesArgs(BaseModel):
    key: str | None = Field(
        None,
        max_length=40,
        description="One template's key, to read its greeting and instructions.",
    )


@assistant_tool(
    name="list_agent_templates",
    domain="voice_agents",
    label="Looking through the templates",
    description=(
        "Ready-made starting points for an AI agent from the template gallery: "
        "what each is for, its abilities and what the business still has to "
        "connect. Give a key to read one template's greeting and instructions. "
        "create_voice_agent_draft can start from one with template_key."
    ),
    **VOICE_AGENTS,
    args_model=TemplatesArgs,
    examples=(
        "What agent templates are there?",
        "Is there a template for appointment booking?",
        "Which template suits a courier company?",
        "What does the card support template do?",
    ),
    mirrors="apps.activation.views.list_templates",
)
async def list_agent_templates(ctx: ToolContext, args: TemplatesArgs) -> dict:
    if args.key:
        template = await templates.get_template(args.key)
        return template.dict(exclude={"tests", "featured", "mock_tools"})
    return {
        "items": [
            {
                "key": row.key,
                "name": row.name,
                "category": row.category,
                "for": row.summary,
                "tools": row.tools,
                "hands_over": row.escalation,
                "still_needed": row.connect_later,
            }
            for row in await templates.gallery()
        ],
        "link": "/app/designer/voice-agents/templates",
    }


class AgentArgs(BaseModel):
    voice_agent_id: UUID = Field(description="An id from list_voice_agents.")


@assistant_tool(
    name="voice_agent_versions",
    domain="voice_agents",
    label="Looking up versions",
    description=(
        "An AI agent's versions: number, state, whether it is live, who "
        "published it and when, and its latest test-suite result."
    ),
    **VOICE_AGENTS,
    args_model=AgentArgs,
    examples=(
        "What versions does the support agent have?",
        "When was the sales agent last published?",
        "Is there a draft of the billing agent?",
    ),
    mirrors=f"{STUDIO}.list_versions",
)
async def voice_agent_versions(ctx: ToolContext, args: AgentArgs) -> dict:
    agent = await voice_agent(ctx, args.voice_agent_id)
    versions = await studio.list_versions(voice_agent=agent)
    return {
        "agent": agent.name,
        "items": [
            {
                "id": str(version["id"]),
                "version": version["version"],
                "status": version["status"],
                "live": version["is_live"],
                "published_at": version["published_at"],
                "published_by": version["published_by"],
                "tests_passed": (version["suite"] or {}).get("passed"),
                "tests_total": (version["suite"] or {}).get("total"),
            }
            for version in versions[:30]
        ],
    }


@assistant_tool(
    name="suite_results",
    domain="voice_agents",
    label="Checking test results",
    description=(
        "An AI agent's recent test-suite runs: version, how many scenarios "
        "passed and failed, and critical failures."
    ),
    **VOICE_AGENTS,
    args_model=AgentArgs,
    examples=(
        "Did the support agent pass its tests?",
        "How did the last test run go?",
        "Which version failed critical scenarios?",
    ),
    mirrors=f"{STUDIO}.list_suite_runs",
)
async def suite_results(ctx: ToolContext, args: AgentArgs) -> dict:
    agent = await voice_agent(ctx, args.voice_agent_id)
    runs = await ListSuiteRunsService(voice_agent=agent, limit=10).process()
    return {
        "agent": agent.name,
        "items": [
            {
                "id": run["id"],
                "version": run["version"],
                "status": run["status"],
                "passed": run["passed"],
                "failed": run["failed"],
                "critical_failed": run["critical_failed"],
                "total": run["total"],
                "at": run["created_at"],
            }
            for run in runs
        ],
    }


@assistant_tool(
    name="get_voice_agent_settings",
    domain="voice_agents",
    label="Reading the agent's settings",
    description=(
        "An AI agent's current settings, from its draft if it has one, else "
        "its live version: greeting, instructions, language, tools, handover "
        "queue and when it hands over. Read this before changing an agent."
    ),
    **VOICE_AGENTS,
    args_model=AgentArgs,
    examples=(
        "What does the support agent say when it answers?",
        "Show me the collections agent's instructions",
        "Which tools does the sales agent have?",
    ),
    mirrors=f"{STUDIO}.get_draft",
)
async def get_voice_agent_settings(ctx: ToolContext, args: AgentArgs) -> dict:
    """An agent's settings, from its draft when there is one, else from what is live."""

    agent = await voice_agent(ctx, args.voice_agent_id)
    state = await studio.studio_state(voice_agent=agent)
    version = state["draft"] or state["live"]
    config = dict(version.config or {}) if version else {}
    escalation = config.get("escalation_config") or {}
    name_of = await ability_names(ctx.organisation_id)

    return {
        "agent": agent.name,
        "from": "draft" if state["draft"] else "live" if version else "nothing saved",
        "version": version.version if version else None,
        "greeting": config.get("greeting"),
        "instructions": config.get("system_prompt"),
        "language": config.get("language"),
        "locale": config.get("locale"),
        "tools": config.get("tools") or [],
        # The same list in the words to use with the user.
        "can_do": [name_of(name) for name in config.get("tools") or []],
        "default_queue_id": config.get("default_queue_id"),
        "max_call_seconds": config.get("max_call_seconds"),
        "escalate_when": [
            reason
            for reason, on in (escalation.get("trigger_conditions") or {}).items()
            if on
        ],
        "handoff_message": escalation.get("handoff_message"),
    }
