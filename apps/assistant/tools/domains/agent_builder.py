"""Kora builds and changes AI agents as drafts (AK13).

``create_voice_agent_draft`` makes a new AI agent and fills in its draft in
Agent Studio a piece at a time, while the user watches the page.
``update_voice_agent_draft`` changes the settings of an agent's draft. Neither
publishes: a person tests and publishes the agent in Agent Studio.
"""

from collections import Counter
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from apps.activation.catalog import DESCRIBED
from apps.activation.services import templates
from apps.activation.services.starts import Via, record_start
from apps.assistant.plans.references import pending_step
from apps.assistant.services.changes import building
from apps.assistant.tools import effects
from apps.assistant.tools.domains.studio_write import agent_for, blocked_by, observe
from apps.assistant.tools.registry import register_write_tool
from apps.assistant.tools.spec import Preview, StepBlocked, ToolContext, WriteContract
from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.contact_centres.repositories import (
    contact_centre_repository,
    queue_repository,
)
from apps.voice_agents.repositories import voice_agent_repository
from apps.voice_agents.services.studio import drafts as studio

VoiceTool = Literal[
    "search_approved_knowledge",
    "verify_caller_identity",
    "get_support_case",
    "raise_ticket",
    "request_human_handoff",
    "end_interaction",
    "transfer_to_subagent",
    "switch_language",
]
EscalateWhen = Literal[
    "customer_asks_for_human",
    "anger_or_frustration_detected",
    "query_is_beyond_agent_scope",
    "payment_dispute_raised",
    "legal_compliance_topic",
]

ESCALATE_WORDS = {
    "customer_asks_for_human": "the caller asks for a person",
    "anger_or_frustration_detected": "the caller is upset",
    "query_is_beyond_agent_scope": "it can't help",
    "payment_dispute_raised": "a payment is disputed",
    "legal_compliance_topic": "a legal topic comes up",
}


class AgentSettings(BaseModel):
    """The settings Kora can set. Anything left out stays as it is."""

    greeting: str | None = Field(
        None,
        min_length=1,
        max_length=600,
        title="Greeting",
        description="The first thing the agent says on a call.",
    )
    instructions: str | None = Field(
        None,
        max_length=8000,
        title="Instructions",
        description=(
            "The agent's full instructions: its role, who calls, what it must "
            "do step by step, what it must never do, its tone, and when to "
            "hand over to a person. Written to the agent, in the second person."
        ),
    )
    language: str | None = Field(
        None,
        max_length=20,
        title="Language",
        description="Speech language code such as en or en-US. Leave out to keep it.",
    )
    locale: str | None = Field(
        None,
        max_length=20,
        title="Region",
        description="The callers' region, e.g. en-NG for Nigerian English.",
    )
    tools: list[VoiceTool] | None = Field(
        None,
        title="Tools",
        description=(
            "What the agent can do on a call: search_approved_knowledge "
            "(answer from the knowledge base), verify_caller_identity, "
            "get_support_case, raise_ticket (record a problem for the team), "
            "request_human_handoff, end_interaction, "
            "transfer_to_subagent, switch_language."
        ),
    )
    default_queue_id: UUID | None = Field(
        None, description="Where it hands callers over to: from list_queues."
    )
    max_call_seconds: int | None = Field(
        None, ge=30, le=3600, title="Longest call (seconds)"
    )
    escalate_when: list[EscalateWhen] | None = Field(
        None,
        title="Hand over when",
        description="When the agent should hand the caller to a person.",
    )
    handoff_message: str | None = Field(
        None,
        max_length=600,
        title="Handover message",
        description="What the agent says as it hands the caller over.",
    )


def with_settings(config: dict, settings: AgentSettings) -> dict:
    """The config with the settings given applied; the rest unchanged."""

    changed = dict(config)

    simple = {
        "greeting": settings.greeting,
        "system_prompt": settings.instructions,
        "language": settings.language,
        "locale": settings.locale,
        "tools": settings.tools,
        "max_call_seconds": settings.max_call_seconds,
    }

    changed |= {key: value for key, value in simple.items() if value is not None}

    if settings.default_queue_id is not None:
        changed["default_queue_id"] = str(settings.default_queue_id)

    if settings.escalate_when is not None or settings.handoff_message is not None:
        escalation = dict(changed.get("escalation_config") or {})

        if settings.escalate_when is not None:
            escalation["enable_escalation"] = bool(settings.escalate_when)
            escalation["trigger_conditions"] = {
                reason: True for reason in settings.escalate_when
            }

        if settings.handoff_message is not None:
            escalation["handoff_message"] = settings.handoff_message

        changed["escalation_config"] = escalation

    return changed


async def _queue_name(ctx: ToolContext, queue_id: UUID | None) -> str | None:
    if queue_id is None:
        return None

    queue = await queue_repository.afilter_first(
        organisation_id=ctx.organisation_id, id=queue_id
    )
    if queue is None:
        raise StepBlocked("That queue isn't in your organisation.")

    return queue.name


def _summary(settings: AgentSettings, queue: str | None) -> str:
    parts = []

    if settings.greeting:
        parts.append(f'Greets with "{settings.greeting[:80]}"')
    if settings.instructions:
        parts.append(f"{len(settings.instructions.split())} words of instructions")
    if settings.tools:
        parts.append(f"{len(settings.tools)} tools")

    if settings.escalate_when:
        reasons = ", ".join(ESCALATE_WORDS[each] for each in settings.escalate_when)
        parts.append(f"hands over when {reasons}")

    if queue:
        parts.append(f"to the {queue} queue")

    return "; ".join(parts)


# Create ------------------------------------------------------------------------


class CreateAgentArgs(AgentSettings):
    name: str = Field(
        min_length=2, max_length=120, title="Name", description="The agent's name."
    )
    contact_centre_id: UUID | None = Field(
        None,
        description=(
            "Its contact centre, from list_contact_centres. Leave out to use "
            "the one most of the organisation's AI agents work in."
        ),
    )
    template_key: str | None = Field(
        None,
        max_length=40,
        description=(
            "Start from this template, from list_agent_templates. Anything else "
            "given here replaces the template's; tools are added to its tools."
        ),
    )
    instructions: str | None = Field(
        None,
        min_length=20,
        max_length=8000,
        title="Instructions",
        description=AgentSettings.model_fields["instructions"].description,
    )

    @model_validator(mode="after")
    def _enough_to_start(self):
        if not self.template_key and not (self.greeting and self.instructions):
            raise ValueError(
                "Give a greeting and instructions, or a template_key to start from."
            )
        return self


async def _template(key: str | None):
    if not key:
        return None
    try:
        return await templates.get_template(key)
    except KoraError as error:
        raise blocked_by(error, "That template isn't available.") from None


async def _centre(ctx: ToolContext, centre_id: UUID | None):
    if centre_id is not None:
        centre = await contact_centre_repository.afilter_first(
            related_objects=["organisation"],
            organisation_id=ctx.organisation_id,
            id=centre_id,
        )
        if centre is None:
            raise StepBlocked("That contact centre isn't in your organisation.")

        return centre

    centres = await contact_centre_repository.alist(
        organisation_id=ctx.organisation_id, is_active=True
    )
    if not centres:
        raise StepBlocked("Your organisation has no contact centre yet. Add one first.")

    # Where most of its AI agents already work; the preview names it.
    agents = await voice_agent_repository.for_organisation(ctx.organisation_id)
    used = Counter(agent.contact_centre_id for agent in agents)
    chosen = max(centres, key=lambda centre: used[centre.id])
    centre = await contact_centre_repository.afilter_first(
        related_objects=["organisation"], id=chosen.id
    )
    if centre is None:
        raise StepBlocked("Your organisation has no contact centre yet. Add one first.")

    return centre


async def create_preview(ctx: ToolContext, args: CreateAgentArgs) -> Preview:
    centre = await _centre(ctx, args.contact_centre_id)
    queue = await _queue_name(ctx, args.default_queue_id)
    template = await _template(args.template_key)
    start = f"Starts from the {template.name} template. " if template else ""

    return Preview(
        description=f"Create the AI agent '{args.name}' in {centre.name}",
        before="",
        after=(
            f"Draft in Agent Studio, not published. {start}{_summary(args, queue)}"
        ).strip(),
    )


async def _new_agent(ctx: ToolContext, args: CreateAgentArgs, centre):
    """The agent, with the config and draft hash it starts from."""

    from apps.voice_agents.services.sessions.initialisation import create_voice_agent

    if args.template_key:
        await _template(args.template_key)

        agent, _version, _binding = await templates.create_agent(
            organisation_id=ctx.organisation_id,
            template_key=args.template_key,
            name=args.name,
            contact_centre_id=centre.id,
            via=Via.ASK_KORA,
        )
        return agent, *await _draft_base(agent)

    agent = await create_voice_agent(
        organisation=centre.organisation, contact_centre=centre, name=args.name
    )
    await record_start(
        organisation_id=ctx.organisation_id,
        voice_agent_id=agent.id,
        key=DESCRIBED,
        via=Via.ASK_KORA,
    )

    return agent, {}, None


async def create_execute(ctx: ToolContext, args: CreateAgentArgs, key: str):
    """Create a draft agent and fill it in, one section at a time.

    Saving in stages lets the user watch the studio fill up. Each save passes the
    hash of the one before, so an edit made by the user meanwhile is not
    overwritten.
    """

    centre = await _centre(ctx, args.contact_centre_id)
    await _queue_name(ctx, args.default_queue_id)
    agent, config, draft_hash = await _new_agent(ctx, args, centre)

    if args.template_key and args.tools:
        kept = config.get("tools") or []
        args = args.model_copy(
            update={"tools": list(dict.fromkeys([*kept, *args.tools]))}
        )

    link = f"/app/designer/voice-agents/{agent.id}"

    # The first save makes the draft, so the studio has something to show.
    stages = [
        args.model_dump(include={"greeting", "language", "locale"}),
        args.model_dump(include={"instructions"}),
        args.model_dump(
            include={
                "tools",
                "default_queue_id",
                "max_call_seconds",
                "escalate_when",
                "handoff_message",
            }
        ),
    ]

    state: dict = {}

    try:
        for number, stage in enumerate(stages):
            config = with_settings(config, AgentSettings.model_validate(stage))
            state = await studio.save_draft(
                voice_agent=agent, config=config, base_hash=draft_hash
            )
            draft_hash = state["draft_hash"]

            if number == 0:
                await building.show_building(
                    ctx,
                    kind="voice_agent",
                    record_id=str(agent.id),
                    label=agent.name,
                    link=link,
                )
            else:
                await building.voice_agent_changed(ctx, agent.id)
    except KoraError as error:
        raise blocked_by(error, "Couldn't fill in the agent's settings.") from None

    draft = state.get("draft")
    result = {
        "voice_agent_id": str(agent.id),
        "voice_agent_version_id": str(draft.id) if draft else None,
        "name": agent.name,
        "published": False,
        "link": link,
    }

    return await effects.record(ctx, key, "create_voice_agent_draft", result)


register_write_tool(
    name="create_voice_agent_draft",
    domain="agent_builder",
    label="Building the AI agent",
    description=(
        "Create a new AI agent with its greeting, instructions, tools and "
        "handover, or from a template, saved as a draft in Agent Studio. "
        "The user watches it fill in. Never publishes: someone tests and "
        "publishes it there. Proposes a plan step. When the user also wants a "
        "workflow, propose create_workflow_draft in the same message, using "
        "'$step:1.voice_agent_id' for this agent."
    ),
    permission=Permission.VOICE_AGENTS_EDIT,
    args_model=CreateAgentArgs,
    examples=(
        "Create a voice agent for loan repayment reminders",
        "Build me an AI agent that answers billing questions",
        "Design a new voice agent",
        "Set up an agent to take support calls",
    ),
    mirrors="apps.voice_agents.views.agents.create_agent",
    write=WriteContract(
        dry_run=create_preview,
        execute=create_execute,
        observe=observe,
        editable_fields=(
            "name",
            "greeting",
            "instructions",
            "handoff_message",
            "max_call_seconds",
        ),
    ),
)


# Update ------------------------------------------------------------------------


class UpdateAgentArgs(AgentSettings):
    voice_agent_id: UUID = Field(
        description=(
            "The AI agent: from list_voice_agents, or '$step:N.voice_agent_id' "
            "for one an earlier step creates."
        )
    )


def _change_words(changes: list[dict]) -> tuple[str, str]:
    def shown(value) -> str:
        text = ", ".join(map(str, value)) if isinstance(value, list) else str(value)
        return text if len(text) <= 80 else f"{text[:77]}…"

    before = "; ".join(
        f"{row['label']}: {shown(row['before'])}"
        for row in changes
        if row["before"] not in (None, "", [])
    )

    after = "; ".join(f"{row['label']}: {shown(row['after'])}" for row in changes)

    return before, after


async def _draft_base(agent) -> tuple[dict, str | None]:
    state = await studio.studio_state(voice_agent=agent)
    base = state["draft"] or state["live"]
    return (dict(base.config or {}) if base else {}), state["draft_hash"]


async def update_preview(ctx: ToolContext, args: UpdateAgentArgs) -> Preview:
    step = pending_step(args.voice_agent_id)
    queue = await _queue_name(ctx, args.default_queue_id)

    if step is not None:
        return Preview(
            description=f"Change the settings of the AI agent from step {step}",
            after=_summary(args, queue) or "No changes",
        )

    agent = await agent_for(ctx, args.voice_agent_id)
    config, _hash = await _draft_base(agent)
    changes = studio.diff_configs(config, with_settings(config, args))
    if not changes:
        raise StepBlocked(f"{agent.name} already has these settings.")

    before, after = _change_words(changes)
    return Preview(
        description=f"Change {agent.name}'s draft: "
        + ", ".join(row["label"].lower() for row in changes[:4]),
        before=before,
        after=f"{after}. Draft only, not published",
    )


async def update_execute(ctx: ToolContext, args: UpdateAgentArgs, key: str):
    agent = await agent_for(ctx, args.voice_agent_id)
    await _queue_name(ctx, args.default_queue_id)
    config, draft_hash = await _draft_base(agent)
    link = f"/app/designer/voice-agents/{agent.id}"
    await building.show_building(
        ctx, kind="voice_agent", record_id=str(agent.id), label=agent.name, link=link
    )

    try:
        state = await studio.save_draft(
            voice_agent=agent, config=with_settings(config, args), base_hash=draft_hash
        )
    except KoraError as error:
        raise blocked_by(error, "Couldn't change the draft.") from None

    await building.voice_agent_changed(ctx, agent.id)
    draft = state["draft"]
    result = {
        "voice_agent_id": str(agent.id),
        "voice_agent_version_id": str(draft.id) if draft else None,
        "draft_version": draft.version if draft else None,
        "published": False,
        "link": link,
    }

    return await effects.record(ctx, key, "update_voice_agent_draft", result)


register_write_tool(
    name="update_voice_agent_draft",
    domain="agent_builder",
    label="Updating the AI agent",
    description=(
        "Change an AI agent's settings in its draft: greeting, instructions, "
        "language, tools, handover queue and when to hand over. Give only "
        "what changes; read get_voice_agent_settings first. Never publishes. "
        "Proposes a plan step."
    ),
    permission=Permission.VOICE_AGENTS_EDIT,
    args_model=UpdateAgentArgs,
    mirrors="apps.voice_agents.views.studio.patch_draft",
    examples=(
        "Change the support agent's greeting",
        "Let the collections agent hand over to the payments queue",
        "Give the agent the knowledge search tool",
        "Rewrite the sales agent's instructions",
    ),
    write=WriteContract(
        dry_run=update_preview,
        execute=update_execute,
        observe=observe,
        editable_fields=("greeting", "instructions", "handoff_message"),
    ),
)
