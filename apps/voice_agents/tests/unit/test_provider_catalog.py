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
    assert raw["model"] == "openai/gpt-6-sol"


def test_normalize_legacy_model_into_pipeline():
    raw = normalize_voice_agent_config(
        {
            "greeting": "Hello",
            "model": "openai/gpt-6-luna",
            "tools": ["end_interaction"],
            "transcription_config": {"stt_model": "deepgram/nova-3:en"},
            "voice": "alloy",
            "speech_config": {"ambient_sound": "city"},
        }
    )

    assert raw["pipeline"]["llm"]["provider"] == "openai"
    assert raw["pipeline"]["llm"]["model"] == "gpt-6-luna"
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
    assert inference_id_for("llm", "openai", "gpt-6-sol") == "openai/gpt-6-sol"
    assert inference_id_for("tts", "elevenlabs", "eleven_turbo_v2_5") is None


def test_worker_catalog_is_a_copy_of_the_platform_catalog():
    import importlib.util
    from pathlib import Path

    import apps.voice_agents.provider_catalog as platform

    path = (
        Path(__file__).resolve().parents[4]
        / "voice_worker"
        / "config"
        / "provider_catalog.py"
    )

    spec = importlib.util.spec_from_file_location("worker_provider_catalog", path)
    assert spec and spec.loader
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    assert worker.PROVIDER_CATALOG == platform.PROVIDER_CATALOG
    assert worker.DEFAULT_LANGUAGE == platform.DEFAULT_LANGUAGE
    assert worker.DEFAULT_LOCALE == platform.DEFAULT_LOCALE


def test_every_speech_model_declares_languages_and_features():
    catalog = public_catalog()
    for layer in ("stt", "tts"):
        for provider, entry in catalog[layer].items():
            if entry.get("requires_endpoint"):
                continue
            for row in entry["models"]:
                assert row["languages"], (layer, provider, row["id"])
                assert "language_param" in row["features"], (provider, row["id"])


def test_default_language_is_accepted_by_default_models():
    raw = normalize_voice_agent_config(
        {"greeting": "Hello", "tools": []}, check_compatibility=True
    )
    assert raw["language"] == "en"
    assert raw["locale"] == "en-NG"


def test_publish_refuses_a_language_the_stt_model_rejects():
    with pytest.raises(ValueError, match="'en-NG'.*Did you mean"):
        normalize_voice_agent_config(
            {"greeting": "Hello", "language": "en-NG", "tools": []},
            check_compatibility=True,
        )


def test_drafts_keep_saving_while_a_language_is_wrong():
    raw = normalize_voice_agent_config(
        {"greeting": "Hello", "language": "en-NG", "tools": []}
    )
    assert raw["language"] == "en-NG"


def test_publish_checks_the_tts_model_too():
    # Deepgram Nova-3 accepts en-US; Cartesia takes the bare code only.
    with pytest.raises(ValueError, match="tts model cartesia/sonic-3"):
        normalize_voice_agent_config(
            {"greeting": "Hello", "language": "en-US", "tools": []},
            check_compatibility=True,
        )


def test_removed_models_are_unknown():
    for layer, provider, model in (
        ("tts", "cartesia", "sonic-2"),
        ("llm", "openai", "gpt-4o-mini"),
        ("tts", "openai", "gpt-4o-tts"),
    ):
        errors = validate_pipeline_selection(
            layer=layer, provider=provider, model=model
        )
        assert errors and "unknown model" in errors[0]


def test_migration_moves_agents_to_current_models():
    import importlib

    migration = importlib.import_module(
        "apps.voice_agents.migrations.0013_current_provider_models"
    )

    config = {
        "greeting": "Hi",
        "model": "openai/gpt-4o-mini",
        "pipeline": {
            "llm": {"provider": "openai", "model": "gpt-6-sol"},
            "stt": {"provider": "openai", "model": "gpt-4o-mini-transcribe"},
            "tts": {"provider": "cartesia", "model": "sonic-2"},
        },
        "transcription_config": {
            "stt_model": "openai/gpt-4o-mini-transcribe",
            "tts_model": "cartesia/sonic-2",
        },
        "tools": [],
    }

    updated = migration.updated_config(config)
    assert updated["model"] == "openai/gpt-6-sol"
    assert updated["pipeline"]["llm"]["model"] == "gpt-6-sol"
    # A budget model that still works stays.
    assert updated["pipeline"]["stt"]["model"] == "gpt-4o-mini-transcribe"
    assert updated["pipeline"]["tts"]["model"] == "sonic-3.6"
    assert updated["transcription_config"] == {
        "stt_model": "openai/gpt-4o-mini-transcribe",
        "tts_model": "cartesia/sonic-3.6",
    }
    normalize_voice_agent_config(updated, check_compatibility=True)

    assert migration.updated_config({"model": "gpt-4o-mini"}) == {
        "model": "openai/gpt-6-sol"
    }
    assert migration.updated_config({"model": "test-model"}) is None


def test_switching_provider_needs_no_other_change():
    raw = normalize_voice_agent_config(
        {
            "greeting": "Hello",
            "pipeline": {
                "stt": {"provider": "openai", "model": "gpt-4o-transcribe"},
                "tts": {"provider": "elevenlabs", "model": "eleven_turbo_v2_5"},
            },
            "transcription_config": {"speaker_diarization": True},
            "tools": [],
        },
        check_compatibility=True,
    )
    # Diarization stays asked for; the worker leaves it off for OpenAI.
    assert raw["transcription_config"]["speaker_diarization"] is True


def test_each_provider_offers_one_budget_model():
    catalog = public_catalog()
    for layer in ("llm", "stt", "tts"):
        for provider, entry in catalog[layer].items():
            if entry.get("requires_endpoint") or provider == "cartesia":
                continue  # Cartesia sells no cheaper current model.

            budget = [row["id"] for row in entry["models"] if row.get("budget")]
            assert len(budget) == 1, (layer, provider, budget)


def test_reasoning_llms_take_no_temperature():
    from apps.voice_agents.provider_catalog import takes_temperature

    for model in (
        "openai/gpt-6-sol",
        "openai:gpt-6-luna",
        "gpt-6-sol",
        "anthropic/claude-haiku-5-5",
    ):
        assert takes_temperature(model) is False, model

    # Unknown or test models keep their temperature.
    assert takes_temperature("test-model") is True
    assert takes_temperature(None) is True


def test_multilingual_needs_a_voice_that_reads_the_text():
    from apps.voice_agents.provider_catalog import validate_compatibility

    def check(layer, provider, model):
        return validate_compatibility(
            layer=layer, provider=provider, model=model, language="multi"
        )

    assert check("stt", "deepgram", "nova-3") == []
    assert check("tts", "elevenlabs", "eleven_multilingual_v2") == []
    assert check("tts", "openai", "gpt-4o-mini-tts") == []
    (error,) = check("tts", "cartesia", "sonic-3")
    assert "switch_language" in error
