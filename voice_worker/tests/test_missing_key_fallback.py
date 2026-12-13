"""A provider the worker has no key for falls back instead of ending the call."""

import pytest
from livekit.agents import llm, tts

from voice_worker.builders.pipeline.providers import build_llm, build_tts
from voice_worker.builders.pipeline.resolve import resolve_llm, resolve_tts
from voice_worker.config.schemas import (
    AgentConfig,
    LlmSelection,
    PipelineConfig,
    TtsSelection,
)
from voice_worker.config.settings import reset_settings


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    monkeypatch.setenv("VOICE_PIPELINE_MODE", "plugins")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("CARTESIA_API_KEY", "ca-test")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ELEVEN_API_KEY", raising=False)
    reset_settings()
    yield
    reset_settings()


def test_llm_without_a_key_uses_the_platform_default():
    config = AgentConfig(
        pipeline=PipelineConfig(
            llm=LlmSelection(provider="anthropic", model="claude-sonnet-5-5")
        )
    )

    built = build_llm(resolve_llm(config))

    assert not isinstance(built, llm.FallbackAdapter)
    assert built.model == "gpt-6-sol"


def test_tts_without_a_key_uses_the_platform_default():
    config = AgentConfig(
        pipeline=PipelineConfig(
            tts=TtsSelection(provider="elevenlabs", model="eleven_multilingual_v2")
        )
    )

    built = build_tts(resolve_tts(config))

    assert not isinstance(built, tts.FallbackAdapter)
    assert built.provider == "Cartesia"


def test_a_primary_that_builds_keeps_its_fallback():
    built = build_llm(resolve_llm(AgentConfig()))
    assert not isinstance(built, llm.FallbackAdapter)  # default is its own fallback
    config = AgentConfig(
        pipeline=PipelineConfig(llm=LlmSelection(provider="openai", model="gpt-6-luna"))
    )
    assert isinstance(build_llm(resolve_llm(config)), llm.FallbackAdapter)
