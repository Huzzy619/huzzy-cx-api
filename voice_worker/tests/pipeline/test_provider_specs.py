"""Each provider gets only settings it accepts, spelled the way it expects."""

import pytest
from livekit.agents import stt, tts

from voice_worker.builders.pipeline.components.vad import build_vad
from voice_worker.builders.pipeline.errors import PipelineConfigError
from voice_worker.builders.pipeline.providers import build_stt, build_tts
from voice_worker.builders.pipeline.resolve import resolve_llm, resolve_stt, resolve_tts
from voice_worker.builders.pipeline.specs import llm_spec, stt_spec, tts_spec
from voice_worker.config.schemas import (
    AgentConfig,
    LlmSelection,
    PipelineConfig,
    SttSelection,
    TranscriptionConfig,
    TtsSelection,
)
from voice_worker.config.settings import get_settings, reset_settings


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    monkeypatch.setenv("VOICE_PIPELINE_MODE", "plugins")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("DEEPGRAM_API_KEY", "dg-test")
    monkeypatch.setenv("CARTESIA_API_KEY", "ca-test")
    monkeypatch.setenv("ELEVEN_API_KEY", "el-test")
    reset_settings()
    yield
    reset_settings()


def _config(
    *,
    language: str = "en",
    stt_sel: SttSelection | None = None,
    tts_sel: TtsSelection | None = None,
    diarization: bool = False,
) -> AgentConfig:
    return AgentConfig(
        language=language,
        pipeline=PipelineConfig(stt=stt_sel, tts=tts_sel),
        transcription_config=TranscriptionConfig(speaker_diarization=diarization),
    )


def _stt_kwargs(config: AgentConfig, mode: str = "plugins") -> dict:
    resolved = resolve_stt(config)
    return stt_spec(resolved.provider, mode=mode).plugin_kwargs(
        resolved, get_settings()
    )


def _tts_kwargs(config: AgentConfig, mode: str = "plugins") -> dict:
    resolved = resolve_tts(config)
    return tts_spec(resolved.provider, mode=mode).plugin_kwargs(
        resolved, get_settings()
    )


def test_default_agent_sends_deepgram_a_code_it_accepts():
    assert AgentConfig().language == "en"
    assert _stt_kwargs(AgentConfig()) == {
        "model": "nova-3",
        "language": "en",
        "api_key": "dg-test",
    }


def test_language_deepgram_does_not_list_is_refused_before_connecting():
    with pytest.raises(PipelineConfigError, match="'en-NG'.*en-US"):
        resolve_stt(_config(language="en-NG"))


def test_deepgram_diarization_uses_the_plugin_argument():
    kwargs = _stt_kwargs(_config(diarization=True))
    assert kwargs["enable_diarization"] is True


def test_diarization_is_dropped_for_a_model_without_it():
    config = _config(
        stt_sel=SttSelection(provider="openai", model="gpt-4o-transcribe"),
        diarization=True,
    )
    assert resolve_stt(config).diarization is False

    assert _stt_kwargs(config) == {
        "model": "gpt-4o-transcribe",
        "language": "en",
        "api_key": "sk-test",
    }


def test_switching_stt_provider_keeps_only_valid_settings():
    deepgram = _config(language="en-US", diarization=True)
    assert _stt_kwargs(deepgram)["language"] == "en-US"

    openai = _config(
        language="en-US",
        stt_sel=SttSelection(provider="openai", model="gpt-live-transcribe"),
        diarization=True,
    )

    # OpenAI takes ISO 639-1 only: the switch is refused, not sent and failed.
    with pytest.raises(PipelineConfigError, match="openai/gpt-live-transcribe"):
        resolve_stt(openai)


def test_cartesia_gets_its_bare_language_code():
    assert _tts_kwargs(AgentConfig()) == {
        "model": "sonic-3.6",
        "voice": "9626c31c-bec5-4cca-baa8-f8ba9e84c8bc",
        "language": "en",
        "api_key": "ca-test",
    }


def test_tts_without_a_language_option_is_not_sent_one():
    openai = _config(tts_sel=TtsSelection(provider="openai", model="gpt-4o-mini-tts"))
    assert "language" not in _tts_kwargs(openai)

    multilingual = _config(
        tts_sel=TtsSelection(provider="elevenlabs", model="eleven_multilingual_v2")
    )
    assert "language" not in _tts_kwargs(multilingual)

    turbo = _config(
        tts_sel=TtsSelection(provider="elevenlabs", model="eleven_turbo_v2_5")
    )
    assert _tts_kwargs(turbo)["language"] == "en"


def test_inference_mode_appends_the_language_to_the_model():
    kwargs = _stt_kwargs(_config(diarization=True), mode="inference")
    assert kwargs == {"model": "deepgram/nova-3:en", "extra_kwargs": {"diarize": True}}


def test_custom_endpoint_declares_its_own_languages(monkeypatch):
    monkeypatch.setenv(
        "CUSTOM_ENDPOINTS",
        '{"yoruba-asr": {"kind": "stt", "base_url": "https://asr.invalid",'
        ' "transport": "raw_audio", "languages": ["yo"]}}',
    )

    reset_settings()
    yoruba = _config(
        language="yo",
        stt_sel=SttSelection(provider="custom_openai", custom_endpoint_id="yoruba-asr"),
    )
    assert resolve_stt(yoruba).language == "yo"

    english = _config(
        language="en",
        stt_sel=SttSelection(provider="custom_openai", custom_endpoint_id="yoruba-asr"),
    )

    with pytest.raises(PipelineConfigError, match="yoruba-asr"):
        resolve_stt(english)


def test_unknown_custom_endpoint_names_the_setting():
    config = _config(
        stt_sel=SttSelection(provider="custom_openai", custom_endpoint_id="nope")
    )
    with pytest.raises(PipelineConfigError, match="CUSTOM_ENDPOINTS"):
        build_stt(resolve_stt(config))


def test_no_fallback_that_would_refuse_the_language():
    # Nova-2 lists th; the Nova-3 fallback does not, so it must not be added.
    config = _config(
        language="th", stt_sel=SttSelection(provider="deepgram", model="nova-2")
    )
    built = build_stt(resolve_stt(config), vad_instance=build_vad())
    assert not isinstance(built, stt.FallbackAdapter)


def test_fallback_kept_when_it_accepts_the_language():
    config = _config(
        stt_sel=SttSelection(provider="deepgram", model="nova-2"),
        tts_sel=TtsSelection(provider="openai", model="gpt-4o-mini-tts"),
    )
    built = build_stt(resolve_stt(config), vad_instance=build_vad())
    assert isinstance(built, stt.FallbackAdapter)
    assert isinstance(build_tts(resolve_tts(config)), tts.FallbackAdapter)


def _llm_kwargs(config: AgentConfig) -> dict:
    resolved = resolve_llm(config)
    return llm_spec(resolved.provider, mode="plugins").plugin_kwargs(
        resolved, get_settings()
    )


def test_reasoning_llm_gets_an_effort_not_a_temperature():
    kwargs = _llm_kwargs(AgentConfig(temperature=0.3))
    assert kwargs == {
        "model": "gpt-6-sol",
        "reasoning_effort": "low",
        "api_key": "sk-test",
    }


def test_openai_llm_uses_the_responses_api():
    from livekit.plugins import openai

    resolved = resolve_llm(AgentConfig())
    built = llm_spec("openai", mode="plugins").build(resolved, get_settings())
    assert isinstance(built, openai.responses.LLM)


def test_claude_gets_no_sampling_temperature(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "an-test")
    reset_settings()

    config = AgentConfig(
        temperature=0.3,
        pipeline=PipelineConfig(
            llm=LlmSelection(provider="anthropic", model="claude-sonnet-5-5")
        ),
    )

    assert _llm_kwargs(config) == {
        "model": "claude-sonnet-5-5",
        "api_key": "an-test",
        "caching": "ephemeral",
        "max_tokens": 4096,
    }
