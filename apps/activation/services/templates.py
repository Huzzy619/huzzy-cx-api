"""Create agents from templates and keep mock tools off live channels (ACT-10–12)."""

from django.conf import settings
from django.utils import timezone

from apps.activation.cache import template_gallery_cache
from apps.activation.catalog import (
    BLANK,
    BLANK_TEMPLATE,
    DESCRIBED,
    GENERAL_TESTS,
    STARTING_ABILITIES,
    agent_config,
    starter_scenarios,
)
from apps.activation.models import AgentStart, AgentTemplate, AgentTemplateBinding
from apps.activation.repositories import agent_template_repository
from apps.activation.schemas import AgentSetup, GalleryTemplate
from apps.activation.services.starts import record_start, start_of
from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.contact_centres.repositories import contact_centre_repository
from apps.integrations.cache import mock_tools_cache
from apps.integrations.models import ToolDefinition
from apps.integrations.repositories import tool_definition_repository
from apps.voice_agents.models import (
    VoiceAgent,
    VoiceAgentScenario,
    VoiceAgentScenarioGroup,
)
from apps.voice_agents.repositories import voice_agent_repository
from apps.voice_agents.services.sessions.initialisation import (
    create_voice_agent_version,
)

STARTER_SUITE_NAME = "Starter suite"


async def _mock_tools(organisation_id) -> list[str]:
    """Enabled integration tools whose source is the Mockoon mock bank."""

    urls = {"http://mockoon:3001"}
    configured = (getattr(settings, "ENTERPRISE_MOCK_BASE_URL", "") or "").rstrip("/")
    if configured:
        urls.add(configured)

    tools = await tool_definition_repository.enabled(organisation_id)
    return [
        tool.name for tool in tools if (tool.source.base_url or "").rstrip("/") in urls
    ]


async def mock_tool_names(organisation_id) -> set[str]:
    names = await mock_tools_cache.aget_or_build(
        lambda: _mock_tools(organisation_id), scope_id=organisation_id
    )
    return set(names)


def _gallery_row(template: AgentTemplate) -> dict:
    return {
        "key": template.key,
        "name": template.name,
        "category": template.category,
        "industry": template.industry,
        "summary": template.summary,
        "greeting": template.greeting,
        "system_prompt": template.system_prompt,
        "tools": template.tools,
        "mock_tools": template.mock_tools,
        "connect_later": template.connect_later,
        "escalation": template.escalation,
        "featured": template.featured,
        "tests": [
            (test.instructions, test.expectations) for test in template.tests.all()
        ],
    }


async def gallery() -> list[GalleryTemplate]:
    """Every published template, in gallery order. Blank is not one of them."""

    async def build():
        return [
            GalleryTemplate(**_gallery_row(row))
            for row in await agent_template_repository.published()
        ]

    return await template_gallery_cache.aget_or_build(build)


async def recommended_for(industry: str) -> str:
    if industry:
        for template in await gallery():
            if template.industry == industry:
                return template.key
    return BLANK


async def catalogue(organisation_id) -> list[dict]:
    """Blank, then the gallery, with the mock tools this organisation has."""

    available = await mock_tool_names(organisation_id)
    return [
        {
            **row.dict(exclude={"tests", "mock_tools"}),
            "mock_tools": [t for t in row.mock_tools if t in available],
            # Listed by the template but not bound: no mock source connected.
            "mock_tools_unavailable": [t for t in row.mock_tools if t not in available],
            "starter_suite_size": len(row.tests or GENERAL_TESTS),
        }
        for row in [GalleryTemplate(**BLANK_TEMPLATE), *await gallery()]
    ]


async def _contact_centre(organisation_id, contact_centre_id):
    if contact_centre_id is not None:
        centre = await contact_centre_repository.afilter_first(
            related_objects=["organisation"],
            organisation_id=organisation_id,
            id=contact_centre_id,
        )
        if centre is None:
            raise NotFoundError("That contact centre isn't in your organisation.")

        return centre

    centre = await (
        contact_centre_repository.filter(
            related_objects=["organisation"], organisation_id=organisation_id
        )
        .order_by("created_at")
        .afirst()
    )
    if centre is None:
        raise ValidationError("Create a contact centre before adding an agent.")

    return centre


async def get_template(template_key: str) -> GalleryTemplate:
    if template_key == BLANK:
        return GalleryTemplate(**BLANK_TEMPLATE)

    for template in await gallery():
        if template.key == template_key:
            return template

    raise NotFoundError("That template is no longer available. Pick another one.")


async def _check_setup(organisation_id, setup: AgentSetup) -> None:
    """The setup went to the browser and back, so its abilities are checked again."""

    lookups, _ = await connected_abilities(organisation_id)
    allowed = {tool.name for tool in lookups}
    if set(setup.tools) - set(STARTING_ABILITIES) or (
        set(setup.integration_tools) - allowed
    ):
        raise ValidationError(
            "One of these abilities is no longer available. Describe the agent again."
        )


@atomic_core
def _create(*, centre, name, template_key, config, mock_tools, tests, via):
    organisation = centre.organisation
    agent = VoiceAgent.objects.create(
        organisation=organisation, contact_centre=centre, name=name
    )
    version = create_voice_agent_version.sync(voice_agent=agent, config=config)
    starter_tests = starter_scenarios(template_key, tests)
    suite = VoiceAgentScenarioGroup.objects.create(
        organisation=organisation,
        voice_agent=agent,
        name=STARTER_SUITE_NAME,
        scenarios=starter_tests,
        is_builtin=False,
    )

    # The same tests in the studio's Suite tab, where they run before publishing.
    VoiceAgentScenario.objects.bulk_create(
        VoiceAgentScenario(
            organisation=organisation,
            voice_agent=agent,
            group=suite,
            name=test["instructions"][:120],
            goal=test["instructions"],
            expectation=test["agent_expectations"],
            judge_enabled=True,
            source=VoiceAgentScenario.Source.TEMPLATE,
        )
        for test in starter_tests
    )

    binding = AgentTemplateBinding.objects.create(
        organisation=organisation,
        voice_agent=agent,
        template_key=template_key,
        mock_tools=mock_tools,
        starter_suite_id=suite.id,
    )

    AgentStart.objects.create(
        organisation=organisation,
        voice_agent_id=agent.id,
        via=via,
        **start_of(template_key),
    )

    return agent, version, binding


async def create_agent(
    *,
    organisation_id,
    template_key: str = BLANK,
    name: str = "",
    contact_centre_id=None,
    setup: AgentSetup | None = None,
    via: str = AgentStart.Via.CONSOLE,
):
    """An agent from a template, or from ``setup`` when it was described."""

    centre = await _contact_centre(organisation_id, contact_centre_id)
    mocks: list[str] = []
    tests: list[tuple[str, str]] = []

    if setup is not None:
        await _check_setup(organisation_id, setup)
        template_key = DESCRIBED
        default_name = "New voice agent"
        config = agent_config(**setup.dict())
    else:
        template = await get_template(template_key)
        available = await mock_tool_names(organisation_id)
        mocks = [tool for tool in template.mock_tools if tool in available]
        tests = template.tests
        default_name = template.name

        config = agent_config(
            greeting=template.greeting,
            system_prompt=template.system_prompt,
            tools=template.tools,
            integration_tools=mocks,
        )

    return await _create(
        centre=centre,
        name=(name.strip() or default_name)[:120],
        template_key=template_key,
        config=config,
        mock_tools=mocks,
        tests=tests,
        via=via,
    )


async def record_studio_start(*, organisation_id, voice_agent_id, key: str) -> None:
    """Someone filled in an existing agent from the studio's "Start from…"."""

    if key != DESCRIBED:
        await get_template(key)

    agent = await voice_agent_repository.in_organisation(
        organisation_id=organisation_id, agent_id=voice_agent_id
    )
    if agent is None:
        raise NotFoundError("Voice agent not found.")

    await record_start(
        organisation_id=organisation_id,
        voice_agent_id=agent.id,
        key=key,
        via=AgentStart.Via.STUDIO,
    )


async def connected_abilities(organisation_id):
    """The organisation's own enabled tools: (ones that look up, ones that change).

    Mock-data tools are left out: only a template may bind those.
    """

    mocks = await mock_tool_names(organisation_id)
    tools = [
        tool
        for tool in await tool_definition_repository.enabled(organisation_id)
        if tool.name not in mocks
    ]

    read = ToolDefinition.ActionTier.READ

    return (
        [tool for tool in tools if tool.action_tier == read],
        [tool for tool in tools if tool.action_tier != read],
    )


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
