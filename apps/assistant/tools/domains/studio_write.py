"""Write tools that draft things for people to finish (AK09): a campaign
draft, a test scenario from a conversation, and a prompt change saved as a
voice agent's draft. None of them goes live: a campaign still needs
approval, and a draft is published only in Agent Studio (S31 gate).
"""

from typing import Literal
from uuid import UUID

from django.http import Http404
from pydantic import BaseModel, Field

from apps.assistant.tools import effects
from apps.assistant.tools.registry import register_write_tool
from apps.assistant.tools.spec import Preview, StepBlocked, ToolContext, WriteContract
from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.contact_centres.models import ChannelConnection
from apps.contact_centres.repositories.contact_centre import (
    channel_connection_repository,
)
from apps.voice_agents.services.control import GetVoiceAgentService
from apps.voice_agents.services.studio import drafts as studio


async def agent_for(ctx: ToolContext, agent_id: UUID):
    try:
        return await GetVoiceAgentService(
            organisation_id=ctx.organisation_id, agent_id=agent_id
        ).process()
    except Http404:
        raise StepBlocked("That AI agent isn't in your organisation.") from None


def blocked_by(error: Exception, fallback: str) -> StepBlocked:
    return StepBlocked(getattr(error, "message", "") or str(error) or fallback)


async def observe(ctx: ToolContext, args, key: str):
    return await effects.recorded(ctx, key)


# Campaign draft ---------------------------------------------------------


class CampaignDraftArgs(BaseModel):
    name: str = Field(
        min_length=2, max_length=150, title="Name", description="The campaign's name."
    )
    voice_agent_id: UUID = Field(
        description="The AI agent that will make the calls: from list_voice_agents."
    )
    purpose: Literal["service", "operational", "collections"] = Field(
        "service", title="Purpose", description="What the calls are for."
    )
    description: str = Field(
        "", max_length=500, title="Description", description="Notes for the team."
    )


async def _voice_line(ctx: ToolContext, agent):
    line = await channel_connection_repository.afilter_first(
        organisation_id=ctx.organisation_id,
        contact_centre_id=agent.contact_centre_id,
        channel=ChannelConnection.Channel.VOICE,
        status=ChannelConnection.Status.ACTIVE,
    )
    if line is None:
        raise StepBlocked(
            f"{agent.name}'s contact centre has no active phone line for calls."
        )

    return line


async def campaign_preview(ctx: ToolContext, args: CampaignDraftArgs) -> Preview:
    agent = await agent_for(ctx, args.voice_agent_id)
    line = await _voice_line(ctx, agent)
    return Preview(
        description=f"Create a draft campaign '{args.name}' with {agent.name}",
        after=f"Draft, calling from {line.inbound_number or 'the main line'}",
    )


async def campaign_execute(ctx: ToolContext, args: CampaignDraftArgs, key: str):
    from apps.campaigns.schemas import CampaignCreate
    from apps.campaigns.services.board import CreateCampaignService

    agent = await agent_for(ctx, args.voice_agent_id)
    line = await _voice_line(ctx, agent)
    payload = CampaignCreate(
        contact_centre_id=agent.contact_centre_id,
        channel_connection_id=line.id,
        name=args.name,
        voice_agent_id=agent.id,
        purpose=args.purpose,
        description=args.description,
    )

    try:
        campaign = await CreateCampaignService(
            organisation_id=ctx.organisation_id, payload=payload, actor=ctx.principal
        ).process()
    except (Http404, KoraError) as error:
        raise blocked_by(error, "Couldn't create the campaign.") from None

    result = {
        "campaign_id": str(campaign.id),
        "name": campaign.name,
        "status": campaign.status,
        "link": f"/app/designer/campaigns/{campaign.id}",
    }

    return await effects.record(ctx, key, "create_campaign_draft", result)


register_write_tool(
    name="create_campaign_draft",
    domain="studio_write",
    label="Drafting the campaign",
    description=(
        "Create an outbound campaign as a draft, with its AI agent. Someone "
        "still adds the audience and sends it for approval. Proposes a plan "
        "step."
    ),
    permission=Permission.CAMPAIGNS_EDIT,
    args_model=CampaignDraftArgs,
    examples=(
        "Set up a renewals campaign with the sales agent",
        "Draft a payment reminder campaign",
    ),
    mirrors="apps.campaigns.views.campaigns.create_campaign",
    write=WriteContract(
        dry_run=campaign_preview,
        execute=campaign_execute,
        observe=observe,
        editable_fields=("name", "purpose", "description"),
    ),
)


# Test scenario from a conversation --------------------------------------


class ScenarioArgs(BaseModel):
    interaction_id: UUID = Field(
        description="The conversation: an id from search_interactions."
    )
    voice_agent_id: UUID = Field(description="Whose tests: from list_voice_agents.")
    name: str = Field(
        "", max_length=120, title="Name", description="The scenario's name."
    )


async def scenario_preview(ctx: ToolContext, args: ScenarioArgs) -> Preview:
    from apps.interactions.models import Interaction

    agent = await agent_for(ctx, args.voice_agent_id)
    found = await Interaction.objects.filter(
        organisation_id=ctx.organisation_id, id=args.interaction_id
    ).aexists()
    if not found:
        raise StepBlocked("That conversation isn't in your organisation.")

    name = args.name or f"From conversation {str(args.interaction_id)[:8]}"
    return Preview(
        description=f"Add a test scenario '{name}' to {agent.name}'s tests",
        after="New scenario, not yet run",
    )


async def scenario_execute(ctx: ToolContext, args: ScenarioArgs, key: str):
    from apps.voice_agents.schemas import DeriveScenarioInput
    from apps.voice_agents.services.control import DeriveScenarioService

    try:
        group = await DeriveScenarioService(
            organisation_id=ctx.organisation_id,
            agent_id=args.voice_agent_id,
            payload=DeriveScenarioInput(
                interaction_id=args.interaction_id, name=args.name
            ),
        ).process()
    except (Http404, KoraError) as error:
        raise blocked_by(error, "Couldn't make the test scenario.") from None

    result = {
        "scenario_group_id": str(group.id),
        "name": group.name,
        "voice_agent_id": str(args.voice_agent_id),
    }

    return await effects.record(
        ctx, key, "create_test_scenario_from_interaction", result
    )


register_write_tool(
    name="create_test_scenario_from_interaction",
    domain="studio_write",
    label="Making the test scenario",
    description=(
        "Turn a real conversation into a test scenario for an AI agent's test "
        "suite. Proposes a plan step."
    ),
    permission=Permission.VOICE_AGENTS_EDIT,
    args_model=ScenarioArgs,
    examples=(
        "Make a test from this call",
        "Add this conversation to the support agent's tests",
    ),
    mirrors="apps.voice_agents.views.agents.derive_scenario",
    write=WriteContract(
        dry_run=scenario_preview,
        execute=scenario_execute,
        observe=observe,
        editable_fields=("name",),
    ),
)


# Prompt change as a draft -----------------------------------------------


class PromptChangeArgs(BaseModel):
    voice_agent_id: UUID = Field(description="The AI agent: from list_voice_agents.")
    instruction: str = Field(
        min_length=5,
        max_length=1000,
        title="Change",
        description=(
            "The change to its instructions in plain words, e.g. 'Offer a "
            "callback before transferring to a person'."
        ),
    )


async def _base(agent) -> tuple[dict, str | None, int | None]:
    """The config to change (the current draft, else the live version), the
    draft's hash, and the live version number."""

    state = await studio.studio_state(voice_agent=agent)
    draft, live = state["draft"], state["live"]
    base = draft or live

    return (
        dict(base.config or {}) if base else {},
        state["draft_hash"],
        live.version if live else None,
    )


async def prompt_preview(ctx: ToolContext, args: PromptChangeArgs) -> Preview:
    agent = await agent_for(ctx, args.voice_agent_id)
    _config, draft_hash, live = await _base(agent)
    before = f"v{live} live" if live else "Not published yet"

    return Preview(
        description=(
            f"Draft a change to {agent.name}'s instructions: {args.instruction}"
        ),
        before=before,
        after=(
            "Draft updated in Agent Studio, not published"
            if draft_hash
            else "New draft in Agent Studio, not published"
        ),
    )


async def prompt_execute(ctx: ToolContext, args: PromptChangeArgs, key: str):
    from apps.voice_agents.services.studio.refine import refine_prompt

    agent = await agent_for(ctx, args.voice_agent_id)
    config, draft_hash, _live = await _base(agent)

    try:
        suggestion = await refine_prompt(
            current_prompt=str(config.get("system_prompt") or ""),
            instruction=args.instruction,
        )
        state = await studio.save_draft(
            voice_agent=agent,
            config=config | {"system_prompt": suggestion["system_prompt"]},
            base_hash=draft_hash,
        )
    except KoraError as error:
        raise blocked_by(error, "Couldn't draft the change.") from None

    draft = state["draft"]
    result = {
        "voice_agent_id": str(agent.id),
        "draft_version": draft.version if draft else None,
        "published": False,
        "link": f"/app/designer/voice-agents/{agent.id}",
    }

    return await effects.record(ctx, key, "draft_voice_agent_prompt_change", result)


register_write_tool(
    name="draft_voice_agent_prompt_change",
    domain="studio_write",
    label="Drafting the prompt change",
    description=(
        "Rewrite an AI agent's instructions with a change and save it as its "
        "draft in Agent Studio. Never publishes: someone reviews, tests and "
        "publishes it there. Proposes a plan step."
    ),
    permission=Permission.VOICE_AGENTS_EDIT,
    args_model=PromptChangeArgs,
    examples=(
        "Make the support agent offer a callback before transferring",
        "Change the sales agent's prompt to mention the new pricing",
    ),
    write=WriteContract(
        dry_run=prompt_preview,
        execute=prompt_execute,
        observe=observe,
        editable_fields=("instruction",),
    ),
)
