"""Activation routes (S33): welcome, templates, mock confirmation, sample data."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from ninja import Router, Schema
from ninja.errors import HttpError
from pydantic import Field

from apps.activation.services import onboarding, sample_data, templates
from apps.common.exceptions import KoraError
from apps.common.permissions import Permission
from apps.common.security import UniversalAuthBearer, require_permission

router = Router(tags=["activation"], auth=UniversalAuthBearer())
agents_router = Router(tags=["voice-agents"], auth=UniversalAuthBearer())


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


class TemplateRead(Schema):
    key: str
    name: str
    industry: str
    summary: str
    greeting: str
    tools: list[str]
    mock_tools: list[str]
    mock_tools_unavailable: list[str]
    connect_later: list[str]
    escalation: str
    starter_suite_size: int


class FromTemplateInput(Schema):
    template_key: str = Field(min_length=1, max_length=40)
    name: str = Field(default="", max_length=120)


class FromTemplateOutput(Schema):
    agent_id: UUID
    version_id: UUID
    template_key: str
    mock_tools: list[str]
    starter_suite_id: UUID | None = None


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
    profile = await onboarding.get_profile(request.auth.organisation_id)
    return await onboarding.profile_payload(profile)


@router.post("/onboarding/profile", response=ProfileRead)
@require_permission(Permission.ORGANISATIONS_MANAGE)
async def post_profile(request, payload: ProfileInput):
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
    from asgiref.sync import sync_to_async

    from apps.integrations.cache import agent_templates_cache

    org_id = request.auth.organisation_id
    return await agent_templates_cache.aget_or_build(
        lambda: sync_to_async(templates.catalogue, thread_sensitive=True)(org_id),
        scope_id=org_id,
    )


@router.post("/sample-data", response={201: SampleOutput})
@require_permission(Permission.ORGANISATIONS_MANAGE)
async def post_sample_data(request):
    try:
        count = await sample_data.enable_sample_mode(request.auth.organisation_id)
    except KoraError as exc:
        raise _http(exc) from exc
    return 201, {"sample_mode": True, "count": count}


@router.delete("/sample-data", response=SampleOutput)
@require_permission(Permission.ORGANISATIONS_MANAGE)
async def delete_sample_data(request):
    removed = await sample_data.remove_sample_data(request.auth.organisation_id)
    return {"sample_mode": False, "count": removed}


@agents_router.post("/from-template", response={201: FromTemplateOutput})
@require_permission(Permission.VOICE_AGENTS_EDIT)
async def create_from_template(request, payload: FromTemplateInput):
    from apps.organisations.models import Organisation

    organisation = await Organisation.objects.aget(pk=request.auth.organisation_id)
    try:
        agent, version, binding = await templates.acreate_from_template(
            organisation=organisation,
            template_key=payload.template_key,
            name=payload.name,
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
    try:
        binding = await templates.confirm_mock_tools(
            organisation_id=request.auth.organisation_id,
            voice_agent_id=agent_id,
            actor_id=getattr(request.auth, "user_id", None),
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return _binding_read(binding)
