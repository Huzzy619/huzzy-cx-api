"""What connected AI apps may do: every read tool the person's role allows, and
the drafts listed here. Nothing else that makes a change is ever offered.

This module knows nothing about MCP itself, so the console can use it too.
"""

from typing import Any

from apps.assistant.services.changes.writes import writes_allowed
from apps.assistant.tools.registry import all_tools
from apps.assistant.tools.spec import Scope, ToolKind, ToolSpec
from apps.common.security import SecurityContext

# The only tools that change anything, with descriptions for an AI app. Ask
# Kora's own descriptions talk about plan steps, which don't exist here.
DRAFTS: dict[str, str] = {
    "create_voice_agent_draft": (
        "Create a new AI agent as a draft, from a greeting and instructions or "
        "from a template (list_agent_templates). Makes the draft at once and "
        "returns its id and a link. Never publishes: someone tests and publishes "
        "it in Kora."
    ),
    "update_voice_agent_draft": (
        "Change an AI agent's draft: greeting, instructions, language, tools, "
        "handover queue and when to hand over. Give only what changes, and read "
        "get_voice_agent_settings first. Callers notice nothing until someone "
        "publishes the draft in Kora."
    ),
    "draft_voice_agent_prompt_change": (
        "Have Kora rewrite an AI agent's instructions to include one change "
        "described in plain words, saved as its draft. Use "
        "update_voice_agent_draft when you already have the full new wording. "
        "Never publishes."
    ),
    "create_workflow_draft": (
        "Build a new workflow, the steps a call or message goes through, as a "
        "draft. If it needs a new AI agent, create that first and use its "
        "voice_agent_id. Never publishes: someone reviews and publishes it in "
        "Kora."
    ),
    "update_workflow_draft": (
        "Add, change or remove steps in a workflow's draft. Read get_workflow "
        "first for the step keys. A live workflow keeps running unchanged until "
        "someone publishes the draft in Kora."
    ),
    "create_campaign_draft": (
        "Create an outbound campaign as a draft, with the AI agent that will "
        "make the calls. Calls nobody: someone adds the audience and sends it "
        "for approval in Kora."
    ),
    "create_test_scenario_from_interaction": (
        "Turn a real conversation into a test scenario for an AI agent's test "
        "suite. Adds the scenario; doesn't run it."
    ),
}

# Describes what Ask Kora can see, which isn't what an app can.
NOT_OFFERED = frozenset({"list_my_access"})

# What each group of read tools covers, for the page where someone approves an
# app. None: general help that shares nothing about the business.
AREAS: dict[str, str | None] = {
    "core": None,
    "help": None,
    "changes": None,
    "campaigns_write": None,  # only finds a campaign's id by its name
    "account": "Support cases and channels",
    "analytics": "Reports and figures",
    "billing": "Credits, invoices and your plan",
    "campaigns": "Campaigns",
    "customers": "Customers and their history",
    "inbox": "Notifications",
    "interactions": "Conversations",
    "live": "What is happening on the floor now",
    "routing": "Queues and contact centres",
    "voice_agents": "AI agents and their tests",
    "workflows": "Workflows",
    "workforce": "Teams and people",
}

# Tools fewer people may use than the rest of their group, named on their own.
TOOL_AREAS: dict[str, str] = {
    "audit_search": "The audit log",
    "pending_approvals": "Approvals",
    "security_audit": "The security log",
}

DRAFT_AREAS: dict[str, str] = {
    "create_voice_agent_draft": "AI agents",
    "create_workflow_draft": "Workflows",
    "create_campaign_draft": "Campaigns",
    "create_test_scenario_from_interaction": "Test scenarios",
}


def offered_tools() -> list[ToolSpec]:
    """Every tool an app could be given, before looking at who is asking."""

    return [
        spec
        for spec in all_tools()
        if is_draft(spec)
        or (spec.kind == ToolKind.READ and spec.name not in NOT_OFFERED)
    ]


def is_draft(spec: ToolSpec) -> bool:
    return spec.name in DRAFTS


async def scope_for(spec: ToolSpec, principal: SecurityContext) -> Scope | None:
    """What this person gets from the tool, or None when they may not use it.

    Drafts also follow the workspace's "Allow Ask Kora to make changes".
    """

    scope = spec.scope_for(principal)
    if scope is not None and is_draft(spec) and not await writes_allowed(principal):
        return None

    return scope


async def what_apps_can_do(principal: SecurityContext) -> dict[str, Any]:
    """The same answer in plain words, for the person approving an app."""

    can_read: dict[str, bool] = {}
    can_draft: list[str] = []
    for spec in offered_tools():
        scope = await scope_for(spec, principal)
        if scope is None:
            continue

        if is_draft(spec):
            if spec.name in DRAFT_AREAS:
                can_draft.append(DRAFT_AREAS[spec.name])
        elif area := TOOL_AREAS.get(spec.name, AREAS[spec.domain]):
            only_own = scope == Scope.OWN and can_read.get(area, True)
            can_read[area] = only_own

    return {
        "can_read": sorted(
            f"{area} (only yours)" if only_own else area
            for area, only_own in can_read.items()
        ),
        "can_draft": sorted(can_draft),
    }
