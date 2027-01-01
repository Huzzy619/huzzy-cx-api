"""Activation routes (S33): welcome, templates, mock confirmation, sample data."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from ninja import Router, Schema
from ninja.errors import HttpError

from apps.activation.schemas import (
    AgentStartInput,
    DescribeAgentInput,
    DescribeAgentOutput,
    FromTemplateInput,
    FromTemplateOutput,
    TemplateRead,
)
from apps.activation.services import describe, onboarding, sample_data, templates
from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

# Set-up screens show agents' instructions, so API keys are refused.
people_only = UniversalAuthBearer(allow_api_keys=False)
router = Router(tags=["activation"], auth=people_only)
agents_router = Router(tags=["voice-agents"], auth=people_only)


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


class ProfileRead(Schema):
    goal: str
    industry: str
    welcomed: bool
    welcome_skipped: bool
    recommended_template: str
    checklist_dismissed: bool
    sample_mode: bool
    sample_count: int
    sample_auto_off: bool
    has_real_conversations: bool
    first_test_at: datetime | None = None
    first_real_conversation_at: datetime | None = None


class ProfileInput(Schema):
    goal: Literal["inbound_calls", "whatsapp", "outbound", "explore"] | None = None
    industry: (
        Literal["fintech", "logistics", "healthcare", "retail", "other"] | None
    ) = None
    skipped: bool = False
    checklist_dismissed: bool | None = None


class BindingRead(Schema):
    template_key: str
    mock_tools: list[str]
    mock_confirmed: bool
    blocks_live_channel: bool
    starter_suite_id: UUID | None = None


class SampleOutput(Schema):
    sample_mode: bool
    count: int


@router.get("/onboarding/profile", response=ProfileRead)
@require_permission(Permission.ORGANISATIONS_READ)
async def get_profile(request):
    """The welcome answers, checklist state and sample data state for this
    organisation.

    Used by: web Overview, Conversations, Reports and Settings > Organisation.
    """

    profile = await onboarding.get_profile(request.auth.organisation_id)
    return await onboarding.profile_payload(profile)


@router.post("/onboarding/profile", response=ProfileRead)
@require_permission(Permission.ORGANISATIONS_MANAGE)
async def post_profile(request, payload: ProfileInput):
    """Save the welcome answers, or hide the setup checklist.

    Used by: web Overview, welcome and checklist.
    """

    profile = await onboarding.update_profile(
        request.auth.organisation_id,
        goal=payload.goal,
        industry=payload.industry,
        skipped=payload.skipped,
        dismiss_checklist=payload.checklist_dismissed,
    )
    return await onboarding.profile_payload(profile)


@router.get("/agent-templates", response=list[TemplateRead])
@require_permission(Permission.VOICE_AGENTS_READ)
async def list_templates(request):
    """The agent templates, starting with a blank one, and the practice tools each can
    use here.

    Used by: web Voice agents > Templates and Agent Studio.
    """

    return await templates.catalogue(request.auth.organisation_id)


@router.post("/sample-data", response={201: SampleOutput})
@require_permission(Permission.ORGANISATIONS_MANAGE)
async def post_sample_data(request):
    """Fill the workspace with example conversations, so the screens aren't empty
    before real ones arrive.

    Used by: web Overview, Conversations, Reports and Settings > Organisation.
    """

    try:
        count = await sample_data.enable_sample_mode(request.auth.organisation_id)
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, {"sample_mode": True, "count": count}


@router.delete("/sample-data", response=SampleOutput)
@require_permission(Permission.ORGANISATIONS_MANAGE)
async def delete_sample_data(request):
    """Remove the example conversations.

    Used by: web Overview, Conversations, Reports and Settings > Organisation.
    """

    removed = await sample_data.remove_sample_data(request.auth.organisation_id)
    return {"sample_mode": False, "count": removed}


@agents_router.post("/from-template", response={201: FromTemplateOutput})
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def create_from_template(request, payload: FromTemplateInput):
    """Create an agent from a template, with the answers from its setup form.

    The first draft and a record of the template are saved with it.

    Used by: web Voice agents > Templates (/app/designer/voice-agents/templates) and
    the Overview checklist.
    """

    try:
        agent, version, binding = await templates.create_agent(
            organisation_id=request.auth.organisation_id,
            template_key=payload.template_key,
            name=payload.name,
            contact_centre_id=payload.contact_centre_id,
            setup=payload.setup,
        )
    except KoraError as exc:
        raise _http(exc) from exc

    return 201, {
        "agent_id": agent.id,
        "version_id": version.id,
        "template_key": binding.template_key,
        "mock_tools": binding.mock_tools,
        "starter_suite_id": binding.starter_suite_id,
    }


@agents_router.post("/describe", response=DescribeAgentOutput)
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def describe_agent(request, payload: DescribeAgentInput):
    """Write a starting setup from the person's own words. Saves nothing.

    Used by: web new agent form and Agent Studio, "describe it" box.
    """

    try:
        return await describe.describe_agent(
            organisation_id=request.auth.organisation_id,
            description=payload.description,
        )
    except KoraError as exc:
        raise _http(exc) from exc


@agents_router.post("/{agent_id}/starts", response={204: None})
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def record_start(request, agent_id: UUID, payload: AgentStartInput):
    """Count that an existing agent was filled in again from the studio.

    Used by: web Agent Studio (/app/designer/voice-agents/[id]), when a new setup is
    applied.
    """

    try:
        await templates.record_studio_start(
            organisation_id=request.auth.organisation_id,
            voice_agent_id=agent_id,
            key=payload.template_key,
        )
    except KoraError as exc:
        raise _http(exc) from exc

    return 204, None


def _binding_read(binding) -> dict:
    return {
        "template_key": binding.template_key,
        "mock_tools": binding.mock_tools,
        "mock_confirmed": binding.mock_confirmed_at is not None,
        "blocks_live_channel": binding.blocks_live_channel,
        "starter_suite_id": binding.starter_suite_id,
    }


@agents_router.get("/{agent_id}/template", response=BindingRead)
@require_permission(Permission.VOICE_AGENTS_READ)
async def get_binding(request, agent_id: UUID):
    """Which template an agent came from, and whether it still uses practice tools.

    404 when it wasn't made from one.

    Used by: web Agent Studio, practice tools notice.
    """

    from apps.activation.models import AgentTemplateBinding

    binding = await AgentTemplateBinding.objects.filter(
        organisation_id=request.auth.organisation_id, voice_agent_id=agent_id
    ).afirst()
    if binding is None:
        raise HttpError(404, "This agent was not made from a template.")

    return _binding_read(binding)


@agents_router.post("/{agent_id}/mock-tools/confirm", response=BindingRead)
@require_permission(Permission.VOICE_AGENTS_PUBLISH)
async def confirm_mock_tools(request, agent_id: UUID):
    """Accept that the agent goes live with practice tools, which publishing asks for.

    Used by: web Agent Studio, practice tools notice.
    """

    try:
        binding = await templates.confirm_mock_tools(
            organisation_id=request.auth.organisation_id,
            voice_agent_id=agent_id,
            actor_id=getattr(request.auth, "user_id", None),
        )
    except KoraError as exc:
        raise _http(exc) from exc

    return _binding_read(binding)
