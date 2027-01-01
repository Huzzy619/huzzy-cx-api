"""The template gallery, its admin, and starting an agent from a description."""

import pytest
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.activation.cache import template_gallery_cache
from apps.activation.catalog import BLANK_TEMPLATE, instruction_problems
from apps.activation.models import AgentStart, AgentTemplate, AgentTemplateTest
from apps.activation.services import describe, templates
from apps.activation.starting_templates import (
    STARTING_TEMPLATES,
    add_starting_templates,
)
from apps.common.exceptions import ServiceUnavailableError, ValidationError
from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.voice_agents.models import VoiceAgent, VoiceAgentScenarioGroup
from apps.voice_agents.prompting import prompt_structure_warnings
from apps.voice_agents.schemas import APPROVED_TOOL_NAMES
from backoffice.instructions_editor import to_html
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

SECRET = "agent-templates-test-secret-32byte"
SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET, AUTH_TOKEN_SECRET=SECRET, AUTH_JWT_ALGORITHM="HS256"
)
GOOD = "You are Ada.\n\n# Goal\n\nHelp callers."


@pytest.fixture
def starting_templates(db):
    add_starting_templates(AgentTemplate, AgentTemplateTest)


async def _client(organisation, role="owner"):
    user = await factories.UserFactory.create()
    await factories.MembershipFactory.create(
        organisation=organisation, user=user, role=role
    )
    token = await aissue_hs256_token(
        subject=str(user.pk), organisation_id=str(organisation.id), secret=SECRET
    )

    return AuthenticatedTestAsyncClient(token=token)


async def _tool(organisation, name, tier="read", **fields):
    source, _ = await IntegrationSource.objects.aget_or_create(
        organisation=organisation,
        name="Core banking",
        defaults={
            "source_type": IntegrationSource.SourceType.OPENAPI,
            "base_url": "https://bank.example.com",
            "auth_type": IntegrationSource.AuthType.NONE,
            "status": IntegrationSource.Status.CONNECTED,
        },
    )
    return await ToolDefinition.objects.acreate(
        organisation=organisation,
        source=source,
        name=name,
        action_tier=tier,
        status=ToolDefinition.Status.ENABLED,
        **fields,
    )


# The templates themselves ------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "row", [BLANK_TEMPLATE, *STARTING_TEMPLATES], ids=lambda row: row["key"]
)
def test_starting_templates_are_valid(row):
    assert instruction_problems(row["system_prompt"], row["tools"]) == []
    assert prompt_structure_warnings(row["system_prompt"]) == []
    assert set(row["tools"]) <= APPROVED_TOOL_NAMES
    assert {"request_human_handoff", "end_interaction"} <= set(row["tools"])
    assert "[" not in row["system_prompt"]

    if row is not BLANK_TEMPLATE:
        assert len(row["tests"]) == 5


# Gallery -----------------------------------------------------------------------


@pytest.mark.integration
@override_settings(**SETTINGS)
async def test_the_gallery_follows_the_admin(
    starting_templates, organisation, contact_centre
):
    client = await _client(organisation)
    url = f"/api/v1/{organisation.id}/agent-templates"
    keys = [row["key"] for row in (await client.get(url)).json()]
    assert keys == [
        "blank",
        "front_desk",
        "card_block",
        "delivery_status",
        "appointment_booking",
        "order_status",
        "sales_quotes",
        "payment_reminders",
        "clinic_day_and_night",
    ]

    draft = await AgentTemplate.objects.acreate(
        key="collections", name="Collections", category="Finance", system_prompt=GOOD
    )
    assert "collections" not in str((await client.get(url)).json())
    refused = await client.post(
        f"/api/v1/{organisation.id}/voice-agents/from-template",
        json={"template_key": "collections"},
    )
    assert refused.status_code == 404

    draft.status = AgentTemplate.Status.PUBLISHED
    await draft.asave()
    rows = {row["key"]: row for row in (await client.get(url)).json()}
    assert rows["collections"]["system_prompt"] == GOOD
    assert rows["collections"]["starter_suite_size"] == 5  # the general ones

    draft.status = AgentTemplate.Status.DRAFT
    await draft.asave()
    assert "collections" not in str((await client.get(url)).json())


@pytest.mark.integration
def test_a_cached_gallery_does_not_touch_the_database(starting_templates):
    from asgiref.sync import async_to_sync

    template_gallery_cache.invalidate()
    first = async_to_sync(templates.gallery)()

    with CaptureQueriesContext(
        connection,
    ) as queries:
        assert async_to_sync(templates.gallery)() == first

    assert len(queries) == 0


@pytest.mark.integration
async def test_the_industry_decides_what_is_recommended(starting_templates):
    assert await templates.recommended_for("fintech") == "card_block"
    assert await templates.recommended_for("other") == "front_desk"
    assert await templates.recommended_for("") == "blank"


# Admin -------------------------------------------------------------------------


def _form(**changes):
    data = {
        "name": "Late payments",
        "category": "Finance",
        "industry": "",
        "summary": "Talks to customers about a late payment.",
        "greeting": "Hello, is now a good time?",
        "system_prompt": GOOD,
        "tools": ["get_support_case"],
        "connect_later": "Your billing system\n\n Your payment link ",
        "escalation": "",
        "status": "published",
        "position": "5",
        "tests-TOTAL_FORMS": "1",
        "tests-INITIAL_FORMS": "0",
        "tests-0-instructions": "Say you already paid.",
        "tests-0-expectations": "Thanks them and hands off to check.",
        "tests-0-position": "10",
        **changes,
    }
    # What the rich text editor sends.
    return {**data, "system_prompt": to_html(data["system_prompt"])}


@pytest.fixture
def admin_client(client, db):
    from asgiref.sync import async_to_sync

    user = async_to_sync(factories.UserFactory.create)(
        email="templates-admin@example.com", is_staff=True
    )
    user.is_superuser = True
    user.save()
    client.force_login(user)

    return client


@pytest.mark.integration
def test_staff_add_a_template_in_the_admin(admin_client, starting_templates):
    url = reverse("admin:activation_agenttemplate_add")
    assert admin_client.get(url).status_code == 200
    response = admin_client.post(url, _form())
    assert response.status_code == 302, response.context["adminform"].form.errors
    row = AgentTemplate.objects.get(key="late_payments")
    assert row.system_prompt == GOOD  # Markdown again
    assert row.connect_later == ["Your billing system", "Your payment link"]

    # Looking up a case needs a verified caller; the last two are always on.
    assert row.tools == [
        "verify_caller_identity",
        "get_support_case",
        "request_human_handoff",
        "end_interaction",
    ]

    assert row.tests.count() == 1

    change = reverse("admin:activation_agenttemplate_change", args=[row.pk])
    page = admin_client.get(change).content.decode()
    assert "Your billing system\nYour payment link" in page

    assert (
        admin_client.get(
            reverse("admin:activation_agenttemplate_changelist")
        ).status_code
        == 200
    )

    # A second one with the same name gets its own key.
    admin_client.post(url, _form())
    assert AgentTemplate.objects.filter(key="late_payments_2").exists()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"system_prompt": "# Role\nHelp."}, "You are"),
        ({"system_prompt": GOOD + "x" * 8000}, "8"),
        ({"system_prompt": GOOD + " Use switch_language."}, "Switch language"),
    ],
)
def test_the_admin_refuses_a_bad_template(admin_client, changes, message):
    before = AgentTemplate.objects.count()
    response = admin_client.post(
        reverse("admin:activation_agenttemplate_add"), _form(**changes)
    )
    assert response.status_code == 200
    assert message in str(response.context["adminform"].form.errors["system_prompt"])
    assert AgentTemplate.objects.count() == before


# Creating ----------------------------------------------------------------------


@pytest.mark.integration
@override_settings(**SETTINGS)
async def test_an_agent_goes_in_the_chosen_contact_centre(
    starting_templates, organisation, contact_centre
):
    second = await factories.ContactCentreFactory.create(organisation=organisation)
    elsewhere = await factories.ContactCentreFactory.create(
        organisation=await factories.OrganisationFactory.create()
    )
    client = await _client(organisation)
    url = f"/api/v1/{organisation.id}/voice-agents/from-template"

    async def create(**body):
        return await client.post(url, json={"template_key": "front_desk", **body})

    created = (await create(contact_centre_id=str(second.id), name="Ada")).json()
    agent = await VoiceAgent.objects.aget(pk=created["agent_id"])
    assert (agent.contact_centre_id, agent.name) == (second.id, "Ada")
    refused = await create(contact_centre_id=str(elsewhere.id))
    assert refused.status_code == 404


@pytest.mark.integration
@override_settings(**SETTINGS)
async def test_an_agent_from_a_described_setup(organisation, contact_centre):
    await _tool(organisation, "getBalance")
    await _tool(organisation, "freezeCard", tier="write")
    client = await _client(organisation)
    url = f"/api/v1/{organisation.id}/voice-agents/from-template"

    setup = {
        "greeting": "Hello",
        "system_prompt": GOOD,
        "tools": ["end_interaction"],
        "integration_tools": ["getBalance"],
    }

    response = await client.post(url, json={"name": "Ada", "setup": setup})
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["template_key"] == "described"
    agent = await VoiceAgent.objects.aget(pk=body["agent_id"])
    config = (await agent.versions.aget()).config
    assert config["system_prompt"] == GOOD
    assert config["integration_tools"] == ["getBalance"]
    suite = await VoiceAgentScenarioGroup.objects.aget(pk=body["starter_suite_id"])
    assert len(suite.scenarios) == 5

    for tampered in (
        {**setup, "integration_tools": ["freezeCard"]},
        {**setup, "tools": ["transfer_to_subagent"]},
    ):
        assert (await client.post(url, json={"setup": tampered})).status_code == 400


# Describing --------------------------------------------------------------------


@pytest.fixture
def model(monkeypatch):
    """A stand-in chat model: no real model is ever called."""

    class Model:
        reply = dict(
            name="Clinic reception",
            greeting="Hello, clinic reception.",
            instructions=GOOD,
            abilities=["search_approved_knowledge"],
            still_needed=[],
        )
        messages: list = []

        async def ainvoke(self, messages):
            self.messages = messages
            return self.reply

    async def nothing():
        return None

    fake = Model()
    monkeypatch.setattr(describe, "chat_model_configured", lambda: True)
    monkeypatch.setattr(describe, "build_chat_model", lambda **_: fake)
    monkeypatch.setattr(describe, "structured_model", lambda model, _: model)
    monkeypatch.setattr(describe, "release_db_connection", nothing)

    return fake


DESCRIPTION = "Answer calls for our clinic and take booking requests."


@pytest.mark.integration
async def test_describing_switches_on_only_what_is_safe(model, organisation):
    await _tool(organisation, "getBalance", requires_idv=True)
    await _tool(organisation, "freezeCard", tier="write", display_name="Freeze a card")

    model.reply = {
        **model.reply,
        "abilities": [
            "getBalance",
            "freezeCard",
            "transfer_to_subagent",
            "made_up",
        ],
        "instructions": GOOD + " Use switch_language if asked.",
    }

    result = await describe.describe_agent(
        organisation_id=organisation.id, description=DESCRIPTION
    )
    assert result.setup.integration_tools == ["getBalance"]

    assert result.setup.tools == [
        "verify_caller_identity",  # getBalance is private
        "request_human_handoff",
        "end_interaction",
        "switch_language",  # the instructions rely on it
    ]

    brief = model.messages[1]["content"]
    assert DESCRIPTION in brief
    assert "Freeze a card" in brief.split("need a person to switch them on")[1]


@pytest.mark.integration
async def test_placeholders_are_reported(model, organisation):
    model.reply = {
        **model.reply,
        "greeting": "Welcome to [company name].",
        "still_needed": ["Your opening hours in Knowledge"],
    }

    result = await describe.describe_agent(
        organisation_id=organisation.id, description=DESCRIPTION
    )
    assert result.still_needed == [
        "Your opening hours in Knowledge",
        "Replace [company name] with the real wording",
    ]


@pytest.mark.integration
async def test_an_over_long_result_is_refused_not_cut(model, organisation):
    model.reply = {**model.reply, "instructions": "x" * 8001}
    with pytest.raises(ValidationError, match="too long"):
        await describe.describe_agent(
            organisation_id=organisation.id, description=DESCRIPTION
        )


@pytest.mark.integration
async def test_a_failing_model_gets_a_plain_message(model, organisation, monkeypatch):
    async def ainvoke(_):
        raise RuntimeError("openai: 500")

    model.ainvoke = ainvoke

    with pytest.raises(ServiceUnavailableError, match="Try again, or start from"):
        await describe.describe_agent(
            organisation_id=organisation.id, description=DESCRIPTION
        )

    monkeypatch.setattr(describe, "chat_model_configured", lambda: False)

    with pytest.raises(ServiceUnavailableError, match="template"):
        await describe.describe_agent(
            organisation_id=organisation.id, description=DESCRIPTION
        )


@pytest.mark.integration
@override_settings(**SETTINGS)
async def test_describing_needs_edit_rights_and_saves_nothing(model, organisation):
    url = f"/api/v1/{organisation.id}/voice-agents/describe"
    agent = await _client(organisation, role="agent")
    body = {"description": DESCRIPTION}
    assert (await agent.post(url, json=body)).status_code == 403
    owner = await _client(organisation)
    response = await owner.post(url, json=body)
    assert response.status_code == 200, response.content
    assert response.json()["suggested_name"] == "Clinic reception"
    assert await VoiceAgent.objects.acount() == 0


# Usage -------------------------------------------------------------------------


async def _starts(organisation):
    rows = AgentStart.objects.filter(organisation=organisation).order_by("started_at")
    return [(row.method, row.via, row.template_key) async for row in rows]


@pytest.mark.integration
@override_settings(**SETTINGS)
async def test_every_start_is_counted(starting_templates, organisation, contact_centre):
    client = await _client(organisation)
    base = f"/api/v1/{organisation.id}/voice-agents"
    created = await client.post(
        f"{base}/from-template", json={"template_key": "front_desk"}
    )
    agent_id = created.json()["agent_id"]
    await client.post(f"{base}/from-template", json={"template_key": "blank"})
    setup = {"greeting": "Hello", "system_prompt": GOOD}
    await client.post(f"{base}/from-template", json={"setup": setup})
    again = await client.post(
        f"{base}/{agent_id}/starts", json={"template_key": "order_status"}
    )
    assert again.status_code == 204

    assert await _starts(organisation) == [
        ("template", "console", "front_desk"),
        ("blank", "console", ""),
        ("described", "console", ""),
        ("template", "studio", "order_status"),
    ]

    # Only real templates, on the organisation's own agents.
    unknown = await client.post(
        f"{base}/{agent_id}/starts", json={"template_key": "nope"}
    )
    assert unknown.status_code == 404
    other = await factories.OrganisationFactory.create()
    stranger = await _client(other)
    refused = await stranger.post(
        f"/api/v1/{other.id}/voice-agents/{agent_id}/starts",
        json={"template_key": "blank"},
    )
    assert refused.status_code == 404


@pytest.mark.integration
def test_the_dashboard_shows_how_agents_start(
    admin_client, starting_templates, organisation
):
    import uuid

    from backoffice.metrics.overview import agent_start_kpis
    from backoffice.metrics.sections import voice_ai

    assert [card["value"] for card in agent_start_kpis(7)] == [0, "—", "—"]

    for method, via, key in [
        ("template", "console", "card_block"),
        ("template", "ask_kora", "card_block"),
        ("described", "console", ""),
        ("template", "studio", "order_status"),
    ]:
        AgentStart.objects.create(
            organisation=organisation,
            voice_agent_id=uuid.uuid4(),
            method=method,
            via=via,
            template_key=key,
        )

    cards = agent_start_kpis(7)
    # Filling in an existing agent is a use of the template, not a new agent.
    assert [card["value"] for card in cards] == [3, "Template", "Card support"]
    assert "Used 2 times" in cards[2]["footer"]
    titles = {panel["title"] for panel in voice_ai.build(7)["panels"]}
    assert {"How agents are created", "Most used templates"} <= titles

    page = admin_client.get(reverse("admin:activation_agenttemplate_changelist"))
    uses = {row.key: row.uses for row in page.context["cl"].result_list}
    assert (uses["card_block"], uses["order_status"], uses["front_desk"]) == (2, 1, 0)
    assert (
        admin_client.get(reverse("admin:activation_agentstart_changelist")).status_code
        == 200
    )
