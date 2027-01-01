"""Self-hosted calls can still be denoised, with an ai-coustics licence key."""

import logging
from types import SimpleNamespace

import pytest
from livekit import rtc

from voice_worker.builders.room import RoomOptionsBuilder, ai_coustics_selector
from voice_worker.config.capabilities import Capabilities
from voice_worker.config.schemas import AgentConfig, TranscriptionConfig

SELF_HOSTED = Capabilities(inference_credentials=False, cloud_transport=False)
ON_CLOUD = Capabilities(inference_credentials=True, cloud_transport=True)
DENOISE = AgentConfig(
    greeting="Hi",
    transcription_config=TranscriptionConfig(background_noise_denoising=True),
)


def _params(kind):
    return SimpleNamespace(participant=SimpleNamespace(kind=kind))


def test_a_licence_key_turns_on_ai_coustics_when_self_hosted():
    options = RoomOptionsBuilder(
        DENOISE, SELF_HOSTED, ai_coustics_key="aic-key"
    ).build()
    assert options.audio_input.noise_cancellation is not None


def test_cloud_keeps_krisp_even_with_a_key():
    from voice_worker.builders.room import noise_selector

    options = RoomOptionsBuilder(DENOISE, ON_CLOUD, ai_coustics_key="aic-key").build()
    assert options.audio_input.noise_cancellation is noise_selector


def test_without_a_key_the_call_says_denoising_is_off(caplog):
    with caplog.at_level(logging.WARNING):
        options = RoomOptionsBuilder(DENOISE, SELF_HOSTED).build()

    assert not options.audio_input
    assert "AI_COUSTICS_API_KEY" in caplog.text


@pytest.mark.parametrize(
    ("kind", "filtered"),
    [
        (rtc.ParticipantKind.PARTICIPANT_KIND_SIP, True),
        (rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD, True),
        (rtc.ParticipantKind.PARTICIPANT_KIND_AGENT, False),
    ],
)
def test_people_are_denoised_and_agents_are_not(kind, filtered):
    chosen = ai_coustics_selector("aic-key")(_params(kind))
    assert (chosen is not None) is filtered


def test_the_startup_line_says_ai_coustics_will_denoise(monkeypatch):
    from voice_worker.config.capabilities import describe
    from voice_worker.config.settings import WorkerSettings

    settings = WorkerSettings(
        livekit_url="ws://livekit:7880", ai_coustics_api_key="aic-secret"
    )
    line = describe(settings)
    assert "noise_cancellation=on request (ai-coustics)" in line
    assert "aic-secret" not in line
