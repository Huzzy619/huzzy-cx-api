"""Worker-side pipeline resolve + settings tests (no LiveKit plugins required)."""

from voice_worker.builders.pipeline.resolve import resolve_pipeline
from voice_worker.config.provider_catalog import ambient_clip_name
from voice_worker.config.schemas import (
    AgentConfig,
    LlmSelection,
    PipelineConfig,
    SttSelection,
    TtsSelection,
    parse_agent_config,
)
from voice_worker.config.settings import WorkerSettings, reset_settings


def test_resolve_defaults_when_pipeline_empty():
    config = AgentConfig(greeting="Hi")
    resolved = resolve_pipeline(config)
    assert resolved.llm.provider == "openai"
    assert resolved.llm.model == "gpt-6-sol"
    assert resolved.stt.provider == "deepgram"
    assert resolved.tts.provider == "cartesia"
    assert resolved.llm.inference_id == "openai/gpt-6-sol"


def test_resolve_partial_override():
    config = AgentConfig(
        greeting="Hi",
        pipeline=PipelineConfig(
            llm=LlmSelection(provider="anthropic", model="claude-sonnet-5-5")
        ),
    )

    resolved = resolve_pipeline(config)
    assert resolved.llm.provider == "anthropic"
    assert resolved.stt.provider == "deepgram"
    assert resolved.tts.provider == "cartesia"


def test_resolve_legacy_model_string():
    config = parse_agent_config(
        {
            "greeting": "Hi",
            "model": "openai/gpt-6-luna",
            "transcription_config": {"stt_model": "deepgram/nova-3:en"},
        }
    )

    resolved = resolve_pipeline(config)
    assert resolved.llm.model == "gpt-6-luna"
    assert resolved.stt.model == "nova-3"


def test_custom_endpoints_merge_legacy():
    reset_settings()

    settings = WorkerSettings(
        custom_llm_model="local-llm",
        custom_llm_base_url="https://llm.example/v1",
        custom_llm_api_key="secret",
        custom_speech_endpoints=(
            '{"asr": {"base_url": "https://asr.example", "transport": "raw_audio"}}'
        ),
        custom_endpoints=(
            '{"my-tts": {"kind": "tts", "base_url": "https://tts.example/v1"}}'
        ),
    )

    endpoints = settings.endpoints()
    assert endpoints["local-llm"].kind == "llm"
    assert endpoints["asr"].base_url == "https://asr.example"
    assert endpoints["my-tts"].kind == "tts"
    reset_settings()


def test_pipeline_mode_aliases():
    assert WorkerSettings(voice_pipeline_mode="byo").voice_pipeline_mode == "plugins"
    assert (
        WorkerSettings(voice_pipeline_mode="livekit_inference").voice_pipeline_mode
        == "inference"
    )


def test_ambient_clip_names():
    assert ambient_clip_name("office") == "OFFICE_AMBIENCE"
    assert ambient_clip_name("city") == "CITY_AMBIENCE"
    assert ambient_clip_name("nope") is None


def test_multilingual_agents_need_a_voice_that_reads_the_text():
    import pytest

    from voice_worker.builders.pipeline.errors import PipelineConfigError

    def config(tts_provider, tts_model):
        return AgentConfig(
            system_prompt="Help.",
            language="multi",
            pipeline=PipelineConfig(
                stt=SttSelection(provider="deepgram", model="nova-3"),
                tts=TtsSelection(provider=tts_provider, model=tts_model),
            ),
        )

    resolved = resolve_pipeline(config("elevenlabs", "eleven_multilingual_v2"))
    assert resolved.tts.language == "multi"

    with pytest.raises(PipelineConfigError):
        resolve_pipeline(config("cartesia", "sonic-3"))
