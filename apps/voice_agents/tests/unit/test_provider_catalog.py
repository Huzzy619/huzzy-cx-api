"""Unit tests for provider catalog and pipeline config normalization."""

import pytest

from apps.voice_agents.config_normalize import normalize_voice_agent_config
from apps.voice_agents.provider_catalog import (
    inference_id_for,
    normalize_ambient_id,
    parse_legacy_model_string,
    public_catalog,
    validate_pipeline_selection,
)

pytestmark = pytest.mark.unit


def test_public_catalog_has_defaults_and_layers():
    catalog = public_catalog()
    assert catalog["defaults"]["llm"]["provider"] == "openai"
    assert "openai" in catalog["llm"]
    assert "deepgram" in catalog["stt"]
    assert "cartesia" in catalog["tts"]
    assert any(row["id"] == "office" for row in catalog["ambient"])


def test_parse_legacy_inference_strings():
    assert parse_legacy_model_string("openai/gpt-4o-mini") == ("openai", "gpt-4o-mini")
    assert parse_legacy_model_string("deepgram/nova-3:en") == ("deepgram", "nova-3")
    assert parse_legacy_model_string("gpt-4o-mini") == (None, "gpt-4o-mini")


def test_ambient_ids():
    assert normalize_ambient_id("city") == "city"
    assert normalize_ambient_id("hold") == "hold"
    assert normalize_ambient_id("office") == "office"
    assert normalize_ambient_id("bogus") is None


def test_normalize_empty_pipeline_uses_platform_llm_mirror():
    raw = normalize_voice_agent_config({"greeting": "Hello", "tools": []})
    assert raw["pipeline"] is None
    assert raw["model"] == "openai/gpt-4o-mini"


def test_normalize_legacy_model_into_pipeline():
    raw = normalize_voice_agent_config(
        {
            "greeting": "Hello",
            "model": "openai/gpt-4o",
            "tools": ["end_interaction"],
            "transcription_config": {"stt_model": "deepgram/nova-3:en"},
            "voice": "alloy",
            "speech_config": {"ambient_sound": "city"},
        }
    )
    assert raw["pipeline"]["llm"]["provider"] == "openai"
    assert raw["pipeline"]["llm"]["model"] == "gpt-4o"
    assert raw["pipeline"]["stt"]["provider"] == "deepgram"
    assert raw["pipeline"]["stt"]["model"] == "nova-3"
    assert raw["pipeline"]["tts"]["provider"] == "openai"
    assert raw["pipeline"]["tts"]["voice"] == "alloy"
    assert raw["speech_config"]["ambient_sound"] == "city"


def test_normalize_rejects_unknown_model():
    with pytest.raises(ValueError, match="unknown model"):
        normalize_voice_agent_config(
            {
                "greeting": "Hello",
                "pipeline": {
                    "llm": {"provider": "openai", "model": "not-a-real-model"}
                },
                "tools": [],
            }
        )


def test_validate_custom_requires_endpoint():
    errors = validate_pipeline_selection(
        layer="llm",
        provider="custom_openai",
        model=None,
        custom_endpoint_id=None,
    )
    assert errors


def test_inference_id_mapping():
    assert inference_id_for("llm", "openai", "gpt-4o-mini") == "openai/gpt-4o-mini"
    assert inference_id_for("tts", "elevenlabs", "eleven_turbo_v2_5") is None
