"""S15 Phase D waves: refine/export/derive, checklist, mode config."""

import pytest
from django.test import override_settings

from apps.common.exceptions import ServiceUnavailableError
from apps.voice_agents.schemas import VoiceAgentConfig
from apps.voice_agents.services.sessions.facade import create_voice_agent_version
from apps.voice_agents.services.studio.checklist import evaluate_publish_checklist
from apps.voice_agents.services.studio.refine import refine_prompt
from apps.voice_agents.services.testing.scenarios import (
    derive_scenario_from_session,
    export_scenarios_yaml,
    parse_exported_yaml,
)
from testkit import factories

pytestmark = pytest.mark.integration


@pytest.fixture
def agent(db, organisation, contact_centre):
    return factories.VoiceAgentFactory(
        organisation=organisation, contact_centre=contact_centre, name="Phase D"
    )


def test_voice_agent_config_accepts_mode_and_sub_agents():
    cfg = VoiceAgentConfig.model_validate(
        {
            "greeting": "Hi",
            "model": "gpt-6-sol",
            "mode": "text",
            "system_prompt": "Helpful",
            "tools": ["end_interaction", "transfer_to_subagent"],
            "integration_tools": [],
            "sub_agents": [
                {
                    "name": "billing",
                    "system_prompt": "Handle billing",
                    "tools": ["end_interaction"],
                }
            ],
            "recording_required": True,
            "read_recording_disclosure": True,
            "recording_disclosure": "This call may be recorded.",
        }
    )

    assert cfg.mode == "text"
    assert cfg.sub_agents[0].name == "billing"
    cfg.validate_tools()


async def test_checklist_blocks_missing_disclosure_when_recording_required():
    result = await evaluate_publish_checklist(
        name="Agent",
        config={
            "greeting": "Hi",
            "model": "m",
            "system_prompt": "x",
            "recording_required": True,
            "read_recording_disclosure": False,
            "recording_disclosure": "",
        },
    )

    assert result["ready"] is False
    keys = {item["key"]: item["ok"] for item in result["required"]}
    assert keys["recording_disclosure"] is False


@override_settings(
    OPENAI_API_KEY="",
    ANTHROPIC_API_KEY="",
    GOOGLE_API_KEY="",
    AI_MODEL="",
)
async def test_refine_requires_chat_model_credentials():
    with pytest.raises(ServiceUnavailableError):
        await refine_prompt(current_prompt="Hello", instruction="Make shorter")


async def test_export_and_derive_scenario(db, organisation, contact_centre, agent):
    await create_voice_agent_version(
        voice_agent=agent,
        config={
            "greeting": "Hi",
            "model": "gpt-6-sol",
            "system_prompt": "Help",
            "tools": ["end_interaction"],
        },
    )

    interaction = await factories.InteractionFactory.create(
        organisation=organisation,
        contact_centre=contact_centre,
        is_simulation=True,
    )

    group = await derive_scenario_from_session(
        voice_agent=agent, interaction_id=interaction.id
    )
    assert group.scenarios
    yaml_doc = await export_scenarios_yaml(voice_agent=agent)
    parsed = parse_exported_yaml(yaml_doc)
    assert parsed["scenarios"]
