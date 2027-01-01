"""switch_language retunes speech mid-call, as in LiveKit's Change Language recipe."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.tools.functions import FunctionToolsBuilder
from voice_worker.builders.tools.language import (
    LANGUAGE_SWITCHED,
    provider_instances,
    set_language,
)
from voice_worker.config.schemas import (
    AgentConfig,
    PipelineConfig,
    SttSelection,
    TtsSelection,
)


def _context(tts_provider="cartesia", tts_model="sonic-3"):
    return VoiceAgentContext(
        organisation_id="org",
        voice_session_id="vs-1",
        interaction_id="ix",
        config=AgentConfig(
            system_prompt="Help.",
            language="en",
            tools=["switch_language"],
            pipeline=PipelineConfig(
                stt=SttSelection(provider="deepgram", model="nova-3"),
                tts=TtsSelection(provider=tts_provider, model=tts_model),
            ),
        ),
        client=AsyncMock(),
    )


def _tool(ctx):
    (tool,) = FunctionToolsBuilder(ctx).build()
    return tool


def _session():
    return SimpleNamespace(
        stt=MagicMock(spec=["update_options"]), tts=MagicMock(spec=["update_options"])
    )


async def test_switches_both_speech_layers_and_records_it():
    ctx = _context()
    session = _session()
    result = await _tool(ctx)(SimpleNamespace(session=session), language="fr")
    assert result["status"] == "switched"
    session.stt.update_options.assert_called_once_with(language="fr")
    session.tts.update_options.assert_called_once_with(language="fr")
    event = ctx.client.record_event.await_args.kwargs
    assert event["event_type"] == LANGUAGE_SWITCHED
    assert event["payload"] == {"language": "fr"}


async def test_a_voice_that_reads_the_text_is_left_alone():
    # ElevenLabs Multilingual v2 refuses a language_code; it follows the text.
    session = _session()
    ctx = _context(tts_provider="elevenlabs", tts_model="eleven_multilingual_v2")
    result = await _tool(ctx)(SimpleNamespace(session=session), language="fr")
    assert result["status"] == "switched"
    session.stt.update_options.assert_called_once_with(language="fr")
    session.tts.update_options.assert_not_called()


async def test_a_language_the_models_lack_is_refused():
    session = _session()
    result = await _tool(_context())(SimpleNamespace(session=session), language="xx")
    assert result["status"] == "unsupported"
    session.stt.update_options.assert_not_called()


def test_fallback_and_stream_adapters_are_unwrapped():
    first, second = (
        MagicMock(spec=["update_options"]),
        MagicMock(spec=["update_options"]),
    )
    stream = SimpleNamespace(wrapped_stt=second)
    adapter = SimpleNamespace(_stt_instances=[first, stream])
    assert provider_instances(adapter) == [first, second]
    assert set_language(adapter, "es") == 2
    second.update_options.assert_called_once_with(language="es")


def test_a_provider_without_a_language_option_is_skipped():
    no_language = MagicMock(spec=["update_options"])
    no_language.update_options.side_effect = TypeError("unexpected keyword")
    adapter = SimpleNamespace(
        _tts_instances=[no_language, MagicMock(spec=["update_options"])]
    )
    assert set_language(adapter, "es") == 1


@pytest.mark.parametrize("name", ["switch_language"])
def test_sub_agents_keep_the_language_tool(name):
    from voice_worker.builders.agent.scope import ALWAYS_AVAILABLE

    assert name in ALWAYS_AVAILABLE
