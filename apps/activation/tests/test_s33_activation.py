"""S33: welcome profile, templates with mock tools, sample mode."""

from urllib.parse import urlencode

import pytest
from django.test import override_settings

from apps.activation.models import (
    AgentTemplate,
    AgentTemplateTest,
    OnboardingProfile,
)
from apps.activation.starting_templates import add_starting_templates
from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.interactions.models import Interaction
from apps.voice_agents.models import VoiceAgentScenario, VoiceAgentScenarioGroup
from testkit import factories
from testkit.client import AuthenticatedTestAsyncClient
from testkit.tokens import aissue_hs256_token

pytestmark = pytest.mark.integration

SECRET = "s33-activation-test-secret-32b"
SETTINGS = dict(
    AUTH_JWT_SECRET=SECRET,
    AUTH_TOKEN_SECRET=SECRET,
    AUTH_JWT_ALGORITHM="HS256",
    ENTERPRISE_MOCK_BASE_URL="http://mockoon:3001",
)


@pytest.fixture(autouse=True)
def _starting_templates(db):
    """Tests that flush the database also remove what the migration added."""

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


async def _mock_bank(organisation):
    source = await IntegrationSource.objects.acreate(
        organisation=organisation,
        name="Core banking",
        source_type=IntegrationSource.SourceType.OPENAPI,
        base_url="http://mockoon:3001",
        auth_type=IntegrationSource.AuthType.NONE,
        status=IntegrationSource.Status.CONNECTED,
    )
    await ToolDefinition.objects.acreate(
        organisation=organisation,
        source=source,
        name="getTransaction",
        status=ToolDefinition.Status.ENABLED,
    )


@override_settings(**SETTINGS)
async def test_welcome_profile_round_trip(db, organisation):
    client = await _client(organisation)
    base = f"/api/v1/{organisation.id}/onboarding/profile"
    first = (await client.get(base)).json()
    assert first["welcomed"] is False
    assert first["recommended_template"] == "blank"

    saved = await client.post(
        base, json={"goal": "inbound_calls", "industry": "fintech"}
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["welcomed"] is True
    assert body["recommended_template"] == "card_block"

    dismissed = (await client.post(base, json={"checklist_dismissed": True})).json()
    assert dismissed["checklist_dismissed"] is True
    assert dismissed["goal"] == "inbound_calls"


@override_settings(**SETTINGS)
async def test_agents_cannot_write_profile(db, organisation):
    client = await _client(organisation, role="agent")
    response = await client.post(
        f"/api/v1/{organisation.id}/onboarding/profile", json={"skipped": True}
    )
    assert response.status_code == 403


@override_settings(**SETTINGS)
async def test_every_template_creates_agent_with_five_scenario_suite(
    db, organisation, contact_centre
):
    client = await _client(organisation)
    templates = (await client.get(f"/api/v1/{organisation.id}/agent-templates")).json()
    keys = {row["key"] for row in templates}
    assert keys == {
        "card_block",
        "delivery_status",
        "appointment_booking",
        "order_status",
        "blank",
        "front_desk",
        "sales_quotes",
        "payment_reminders",
        "clinic_day_and_night",
    }

    for key in keys:
        response = await client.post(
            f"/api/v1/{organisation.id}/voice-agents/from-template",
            json={"template_key": key},
        )
        assert response.status_code == 201, response.content
        suite = await VoiceAgentScenarioGroup.objects.aget(
            pk=response.json()["starter_suite_id"]
        )
        assert len(suite.scenarios) == 5
        # The Suite tab lists the same five, each with what the agent should do.
        listed = await client.get(
            f"/api/v1/{organisation.id}/voice-agents/"
            f"{response.json()['agent_id']}/suite/scenarios"
        )
        assert {(row["goal"], row["expectation"]) for row in listed.json()} == {
            (row["instructions"], row["agent_expectations"]) for row in suite.scenarios
        }
        assert all(row["judge_enabled"] for row in listed.json())


@override_settings(**SETTINGS)
async def test_mock_tool_blocks_publish_until_confirmed(
    db, organisation, contact_centre
):
    await _mock_bank(organisation)
    client = await _client(organisation)
    org = f"/api/v1/{organisation.id}"
    templates = (await client.get(f"{org}/agent-templates")).json()
    card = next(row for row in templates if row["key"] == "card_block")
    assert card["mock_tools"] == ["getTransaction"]

    created = (
        await client.post(
            f"{org}/voice-agents/from-template", json={"template_key": "card_block"}
        )
    ).json()

    agent_id = created["agent_id"]
    assert created["mock_tools"] == ["getTransaction"]

    latest = (await client.get(f"{org}/voice-agents/{agent_id}/versions/latest")).json()
    checklist = (
        await client.post(
            f"{org}/voice-agents/{agent_id}/publish-checklist",
            json={"config": latest["config"]},
        )
    ).json()

    assert checklist["ready"] is False
    assert any(item["key"] == "mock_tools" for item in checklist["required"])

    blocked = await client.post(
        f"{org}/voice-agents/{agent_id}/publish?version_id={latest['id']}"
    )
    assert blocked.status_code == 409

    confirmed = (
        await client.post(f"{org}/voice-agents/{agent_id}/mock-tools/confirm")
    ).json()
    assert confirmed["blocks_live_channel"] is False
    # The starter tests have to run first, unless the owner removes them.
    untested = await client.post(
        f"{org}/voice-agents/{agent_id}/publish?version_id={latest['id']}"
    )
    assert untested.status_code == 409
    assert untested.json()["reasons"][0]["code"] == "no_run"
    await VoiceAgentScenario.objects.filter(voice_agent_id=agent_id).adelete()
    published = await client.post(
        f"{org}/voice-agents/{agent_id}/publish?version_id={latest['id']}"
    )
    assert published.status_code == 200, published.content


@override_settings(**SETTINGS)
async def test_without_mock_source_the_template_binds_no_mock_tool(
    db, organisation, contact_centre
):
    client = await _client(organisation)
    templates = (await client.get(f"/api/v1/{organisation.id}/agent-templates")).json()
    card = next(row for row in templates if row["key"] == "card_block")
    assert card["mock_tools"] == []
    assert card["mock_tools_unavailable"] == ["getTransaction"]


@override_settings(**SETTINGS)
async def test_sample_mode_is_excluded_removable_and_ends_on_first_real_conversation(
    db, organisation, contact_centre, channel_connection
):
    client = await _client(organisation)
    org = f"/api/v1/{organisation.id}"
    on = await client.post(f"{org}/sample-data")
    assert on.status_code == 201
    assert on.json()["count"] == 10
    # Idempotent.
    assert (await client.post(f"{org}/sample-data")).json()["count"] == 10

    real = (
        await client.get(f"{org}/analytics/summary?{urlencode({'mode': 'real'})}")
    ).json()
    assert real["current"]["conversations"] == 0
    sample = (
        await client.get(f"{org}/analytics/summary?{urlencode({'mode': 'sample'})}")
    ).json()
    assert sample["current"]["conversations"] == 10

    listed = (await client.get(f"{org}/interactions")).json()
    assert listed["items"] and all(row["is_sample"] for row in listed["items"])
    exported = (await client.get(f"{org}/interactions/export")).json()
    assert exported["count"] == 0

    profile = (await client.get(f"{org}/onboarding/profile")).json()
    assert profile["sample_mode"] is True and profile["sample_count"] == 10

    await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        channel_connection=channel_connection,
    )

    after = await OnboardingProfile.objects.aget(organisation=organisation)
    assert after.sample_mode is False
    assert after.sample_auto_off_at is not None
    assert after.first_real_conversation_at is not None
    # A real conversation now exists: sample data cannot be switched back on.
    assert (await client.post(f"{org}/sample-data")).status_code == 409

    removed = await client.delete(f"{org}/sample-data")
    assert removed.json()["count"] == 10
    assert not await Interaction.objects.filter(
        organisation=organisation, metadata__is_sample=True
    ).aexists()
