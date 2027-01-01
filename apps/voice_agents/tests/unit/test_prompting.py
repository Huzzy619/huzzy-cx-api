"""Unit tests for LiveKit-aligned voice prompt composition."""

import pytest

from apps.voice_agents.prompting import (
    DEFAULT_IDENTITY,
    DEFAULT_SYSTEM_PROMPT_TEMPLATE,
    compose_prompt,
    compose_prompt_from_config,
    prompt_structure_warnings,
)
from apps.voice_agents.schemas import VoiceAgentConfig

pytestmark = pytest.mark.unit


def test_compose_appends_platform_sections():
    composed = compose_prompt(
        system_prompt="You are Pixel, a billing assistant.",
        mode="voice",
        language="en-NG",
    )

    audio = composed.audio
    assert audio.startswith("You are Pixel, a billing assistant.")
    assert "# Output rules" in audio
    assert "plain text only" in audio
    assert "# Conversational flow" in audio
    assert "# Tools" in audio
    assert "# Guardrails" in audio
    assert "Nigerian English or Pidgin" in audio


def test_the_prompt_does_not_list_the_tools():
    """The model gets its tools separately. A list here once left out the
    business's own tools, and agents told callers those systems were down."""

    composed = compose_prompt_from_config(
        {
            "system_prompt": "You are Nneka.",
            "tools": ["raise_ticket"],
            "integration_tools": ["findSlots"],
        }
    )

    assert "# Tools" in composed.text
    assert "raise_ticket" not in composed.text
    assert "Enabled tools" not in composed.text


def test_text_mode_uses_text_output_rules():
    composed = compose_prompt(
        system_prompt="You are a support agent.",
        mode="text",
        language="en-US",
    )

    text = composed.for_mode("text")
    assert "via text chat" in text
    assert "plain text only" not in text
    assert "Nigerian English" not in text


def test_empty_prompt_falls_back_to_default_identity():
    composed = compose_prompt(system_prompt="", mode="voice")
    assert composed.audio.startswith(DEFAULT_IDENTITY.split("\n", 1)[0])
    assert "# Goal" in composed.audio


def test_escalation_and_masking_sections():
    composed = compose_prompt(
        system_prompt="You are Nova.",
        escalation_config={
            "enable_escalation": True,
            "handoff_message": "Connecting you now.",
            "trigger_conditions": {
                "customer_asks_for_human": True,
                "payment_dispute_raised": True,
            },
        },
        sensitive_data_masking=True,
    )

    assert "Escalation is enabled" in composed.audio
    assert "Platform triage may transfer" in composed.audio
    assert "Connecting you now." in composed.audio
    assert "payment dispute" not in composed.audio
    assert "payment card" in composed.audio


def test_compose_from_voice_agent_config():
    config = VoiceAgentConfig.model_validate(
        {
            "greeting": "Hello",
            "model": "gpt-x",
            "system_prompt": "You are Kora support.",
            "mode": "both",
            "tools": ["search_approved_knowledge"],
            "call_security_config": {"sensitive_data_masking": True},
        }
    )

    composed = compose_prompt_from_config(config)
    assert "You are Kora support." in composed.audio
    assert "payment card" in composed.audio
    assert "via text chat" in composed.text


def test_default_template_has_identity_and_goal():
    assert DEFAULT_SYSTEM_PROMPT_TEMPLATE.lower().startswith("you are")
    for heading in ("# Goal", "# Rules", "# When to hand over"):
        assert heading in DEFAULT_SYSTEM_PROMPT_TEMPLATE


def test_prompt_structure_warnings():
    assert prompt_structure_warnings("") == []
    weak = prompt_structure_warnings("Be helpful and answer questions.")
    keys = {row["key"] for row in weak}
    assert "prompt_identity" in keys
    assert "prompt_goal" in keys
    strong = prompt_structure_warnings(
        "You are a billing agent.\n\n# Goal\n\nResolve invoice questions."
    )
    assert strong == []


async def test_checklist_surfaces_prompt_structure_warnings():
    from apps.voice_agents.services.studio.checklist import evaluate_publish_checklist

    result = await evaluate_publish_checklist(
        name="Agent",
        config={
            "greeting": "Hi",
            "model": "m",
            "system_prompt": "Be helpful.",
        },
    )

    assert result["ready"] is True
    warn_keys = {row["key"] for row in result["warnings"] if not row["ok"]}
    assert "prompt_identity" in warn_keys


def test_locale_refines_a_bare_language():
    composed = compose_prompt(system_prompt="", language="en", locale="en-NG")
    assert "appropriate language for en-NG" in composed.audio
    assert "Nigerian English or Pidgin" in composed.audio


def test_a_language_with_a_region_wins_over_the_locale():
    composed = compose_prompt(system_prompt="", language="en-US", locale="en-NG")
    assert "appropriate language for en-US" in composed.audio
    assert "Nigerian English" not in composed.audio


def test_a_locale_for_another_language_is_ignored():
    composed = compose_prompt(system_prompt="", language="fr", locale="en-NG")
    assert "appropriate language for fr" in composed.audio


def test_a_multilingual_agent_follows_the_callers_language():
    from apps.voice_agents.prompting import _language_section

    text = _language_section("multi", "en-NG")
    assert "language the caller is speaking" in text
    assert "multi" not in text
