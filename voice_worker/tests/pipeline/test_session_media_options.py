"""Turn handling, noise cancellation and custom endpoints."""

import pytest
from livekit import rtc

from voice_worker.builders.pipeline import providers
from voice_worker.builders.pipeline.components.turn_handling import TurnHandlingBuilder
from voice_worker.builders.pipeline.custom.providers import resolve_custom_llm
from voice_worker.builders.pipeline.resolve import ResolvedLlm
from voice_worker.builders.room import RoomOptionsBuilder, noise_selector
from voice_worker.config.capabilities import Capabilities
from voice_worker.config.schemas import AgentConfig, SpeechConfig, TranscriptionConfig
from voice_worker.config.settings import reset_settings

SELF_HOSTED = Capabilities(inference_credentials=False, cloud_transport=False)
WITH_CREDS = Capabilities(inference_credentials=True, cloud_transport=False)
ON_CLOUD = Capabilities(inference_credentials=True, cloud_transport=True)


@pytest.fixture(autouse=True)
def _fresh_settings(monkeypatch):
    monkeypatch.setenv("VOICE_PIPELINE_MODE", "plugins")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-platform-openai")
    monkeypatch.setenv("CUSTOM_SPEECH_ENDPOINTS", "{}")
    reset_settings()
    yield
    reset_settings()


@pytest.mark.parametrize("speech", [None, SpeechConfig()])
def test_self_hosted_turn_handling_stays_local(speech):
    options = TurnHandlingBuilder(
        AgentConfig(greeting="Hi", speech_config=speech), SELF_HOSTED
    ).build()
    assert options["turn_detection"].model == "turn-detector-v1-mini"
    assert options["interruption"]["mode"] == "vad"


def test_credentials_enable_cloud_turn_models(monkeypatch):
    monkeypatch.setenv("LIVEKIT_INFERENCE_API_KEY", "APIxxx")
    monkeypatch.setenv("LIVEKIT_INFERENCE_API_SECRET", "secret")
    options = TurnHandlingBuilder(AgentConfig(greeting="Hi"), WITH_CREDS).build()
    assert options["turn_detection"].model == "turn-detector-v1"
    assert options["interruption"]["mode"] == "adaptive"


def test_speech_tuning_is_kept():
    config = AgentConfig(
        greeting="Hi",
        speech_config=SpeechConfig(responsiveness=10, interruption_sensitivity=0),
    )
    options = TurnHandlingBuilder(config, SELF_HOSTED).build()
    assert options["endpointing"]["min_delay"] == pytest.approx(0.2)
    assert options["interruption"]["min_duration"] == pytest.approx(0.8)


def _denoise(value: bool) -> AgentConfig:
    return AgentConfig(
        greeting="Hi",
        transcription_config=TranscriptionConfig(background_noise_denoising=value),
    )


def test_denoise_ignored_off_cloud():
    options = RoomOptionsBuilder(_denoise(True), WITH_CREDS).build()
    assert not options.audio_input


@pytest.mark.parametrize("config", [AgentConfig(greeting="Hi"), _denoise(False)])
def test_noise_cancellation_is_off_unless_asked_for(config):
    assert not RoomOptionsBuilder(config, ON_CLOUD).build().audio_input


def test_noise_cancellation_on_cloud_when_asked_for():
    options = RoomOptionsBuilder(_denoise(True), ON_CLOUD).build()
    assert options.audio_input.noise_cancellation is noise_selector


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (rtc.ParticipantKind.PARTICIPANT_KIND_SIP, "telephony"),
        (rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD, "wideband"),
        (rtc.ParticipantKind.PARTICIPANT_KIND_CONNECTOR, "wideband"),
    ],
)
def test_telephony_noise_model_is_only_for_sip(monkeypatch, kind, expected):
    from livekit.plugins import krisp

    monkeypatch.setattr(krisp, "voice_isolation_telephony", lambda: "telephony")
    monkeypatch.setattr(krisp, "voice_isolation", lambda: "wideband")
    participant = type("P", (), {"kind": kind})()
    params = type("Params", (), {"participant": participant})()
    assert noise_selector(params) == expected


def test_custom_llm_without_key_never_gets_openai_key(monkeypatch):
    monkeypatch.setenv(
        "CUSTOM_ENDPOINTS",
        '{"mine": {"kind": "llm", "base_url": "https://llm.example/v1"}}',
    )
    reset_settings()
    model = resolve_custom_llm("mine")
    assert model._client.api_key == "unused"


def _custom_llm(monkeypatch, extra: str = ""):
    monkeypatch.setenv(
        "CUSTOM_ENDPOINTS",
        '{"mine": {"kind": "llm", "base_url": "https://llm.example/v1"' + extra + "}}",
    )
    reset_settings()
    return providers.build_llm(
        ResolvedLlm(provider="custom_openai", model="", custom_endpoint_id="mine")
    )


def test_custom_provider_has_no_third_party_fallback(monkeypatch):
    from livekit.agents import llm

    assert not isinstance(_custom_llm(monkeypatch), llm.FallbackAdapter)


def test_custom_provider_can_opt_into_platform_fallback(monkeypatch):
    from livekit.agents import llm

    built = _custom_llm(monkeypatch, ', "allow_platform_fallback": true')
    assert isinstance(built, llm.FallbackAdapter)
