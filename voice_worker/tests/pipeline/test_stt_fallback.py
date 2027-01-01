"""A speech-to-text provider that does not stream still gets its fallback."""

import pytest
from livekit.agents import stt

from voice_worker.builders.pipeline.components.stt import STTBuilder
from voice_worker.builders.pipeline.components.vad import build_vad
from voice_worker.config.schemas import AgentConfig, PipelineConfig, SttSelection
from voice_worker.config.settings import reset_settings


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    monkeypatch.setenv("VOICE_PIPELINE_MODE", "plugins")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("DEEPGRAM_API_KEY", "dg-test")
    reset_settings()
    yield
    reset_settings()


async def test_non_streaming_primary_is_wrapped_with_its_fallback():
    config = AgentConfig(
        pipeline=PipelineConfig(
            stt=SttSelection(provider="openai", model="gpt-4o-transcribe")
        )
    )

    built = STTBuilder(config, vad_instance=build_vad()).build()

    assert isinstance(built, stt.FallbackAdapter)
    assert built.capabilities.streaming is True
