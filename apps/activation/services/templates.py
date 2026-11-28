"""Create agents from templates and keep mock tools off live channels (ACT-10–12)."""

import logging

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.activation.catalog import BY_KEY, TEMPLATES, agent_config
from apps.activation.models import AgentTemplateBinding
from apps.common.exceptions import NotFoundError, ValidationError

logger = logging.getLogger(__name__)

STARTER_SUITE_NAME = "Starter suite"


def _mock_base_urls() -> set[str]:
    urls = {"http://mockoon:3001"}
    configured = (getattr(settings, "ENTERPRISE_MOCK_BASE_URL", "") or "").rstrip("/")
    if configured:
        urls.add(configured)
    return urls


def mock_tool_names(organisation_id) -> set[str]:
    """Enabled integration tools whose source is the Mockoon mock bank."""

    from apps.integrations.models import ToolDefinition

    rows = ToolDefinition.objects.filter(
        organisation_id=organisation_id,
        status=ToolDefinition.Status.ENABLED,
    ).select_related("source")
    mocks = _mock_base_urls()
    return {
        row.name
        for row in rows
        if row.source_id and (row.source.base_url or "").rstrip("/") in mocks
    }


def catalogue(organisation_id) -> list[dict]:
    available = mock_tool_names(organisation_id)
    out = []
    for row in TEMPLATES:
        out.append(
            {
                "key": row["key"],
                "name": row["name"],
                "industry": row["industry"],
                "summary": row["summary"],
                "greeting": row["greeting"],
                "tools": row["tools"],
                "mock_tools": [t for t in row["mock_tools"] if t in available],
                # Listed by the template but not bound: no mock source connected.
                "mock_tools_unavailable": [
                    t for t in row["mock_tools"] if t not in available
                ],
                "connect_later": row["connect_later"],
                "escalation": row["escalation"],
                "starter_suite_size": len(row["starter_suite"]),
            }
        )
    return out


def create_from_template(*, organisation, template_key: str, name: str = ""):
    from apps.contact_centres.models import ContactCentre
    from apps.voice_agents.models import VoiceAgent, VoiceAgentScenarioGroup
    from apps.voice_agents.services.session_init import create_voice_agent_version

    template = BY_KEY.get(template_key)
    if template is None:
        raise NotFoundError("Unknown template.")
    centre = (
        ContactCentre.objects.filter(organisation=organisation)
        .order_by("created_at")
        .first()
    )
    if centre is None:
        raise ValidationError("Create a contact centre before adding an agent.")
    available = mock_tool_names(organisation.id)
    mocks = [t for t in template["mock_tools"] if t in available]
    with transaction.atomic():
        agent = VoiceAgent.objects.create(
            organisation=organisation,
            contact_centre=centre,
            name=(name or template["name"]).strip()[:120],
        )
        version = create_voice_agent_version.sync(
            voice_agent=agent, config=agent_config(template, mock_tools=mocks)
        )
        # STUDIO-30 hook: S31 test suites may adopt this group as the starter suite.
        suite = VoiceAgentScenarioGroup.objects.create(
            organisation=organisation,
            voice_agent=agent,
            name=STARTER_SUITE_NAME,
            scenarios=list(template["starter_suite"]),
            is_builtin=False,
        )
        binding = AgentTemplateBinding.objects.create(
            organisation=organisation,
            voice_agent=agent,
            template_key=template_key,
            mock_tools=mocks,
            starter_suite_id=suite.id,
        )
    return agent, version, binding


acreate_from_template = sync_to_async(create_from_template, thread_sensitive=True)


async def binding_for(voice_agent_id) -> AgentTemplateBinding | None:
    return await AgentTemplateBinding.objects.filter(
        voice_agent_id=voice_agent_id
    ).afirst()


async def unconfirmed_mock_tools(
    voice_agent_id, config: dict | None = None
) -> list[str]:
    """Mock tools still bound in ``config`` and not yet confirmed by an owner."""

    binding = await binding_for(voice_agent_id)
    if binding is None or not binding.blocks_live_channel:
        return []
    if config is None:
        return list(binding.mock_tools)
    bound = set(config.get("integration_tools") or [])
    return [t for t in binding.mock_tools if t in bound]


async def confirm_mock_tools(
    *, organisation_id, voice_agent_id, actor_id
) -> AgentTemplateBinding:
    binding = await AgentTemplateBinding.objects.filter(
        organisation_id=organisation_id, voice_agent_id=voice_agent_id
    ).afirst()
    if binding is None:
        raise NotFoundError("This agent was not made from a template.")
    if binding.mock_confirmed_at is None:
        binding.mock_confirmed_at = timezone.now()
        binding.mock_confirmed_by_id = actor_id
        await binding.asave(
            update_fields=["mock_confirmed_at", "mock_confirmed_by_id", "updated_at"]
        )
    return binding
