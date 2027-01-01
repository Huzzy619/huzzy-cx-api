"""AgentSession options the worker sets on every call."""

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from voice_worker.builders import session as session_module
from voice_worker.builders.context import VoiceAgentContext
from voice_worker.config.constants import MAX_TOOL_STEPS
from voice_worker.config.schemas import AgentConfig


def _build(caplog):
    context = VoiceAgentContext(
        organisation_id="org",
        voice_session_id="vs-1",
        interaction_id="ix",
        config=AgentConfig(model="anthropic/claude-sonnet-5-5"),
        client=AsyncMock(),
    )

    fallback = SimpleNamespace(provider="openai", model="gpt-6-sol")
    built = MagicMock()
    with (
        patch.object(session_module, "STTBuilder"),
        patch.object(session_module, "TTSBuilder"),
        patch.object(session_module, "TurnHandlingBuilder"),
        patch.object(session_module, "build_vad"),
        patch.object(session_module, "LLMBuilder") as llm_builder,
        patch.object(session_module, "AgentSession", built),
        caplog.at_level(logging.INFO, logger=session_module.__name__),
    ):
        llm_builder.return_value.build.return_value = fallback
        session_module.SessionBuilder(context).build()

    return built.call_args.kwargs


def test_long_tool_chains_are_allowed(caplog):
    kwargs = _build(caplog)
    assert kwargs["max_tool_steps"] == MAX_TOOL_STEPS > 3


def test_the_log_names_the_model_that_was_built(caplog):
    _build(caplog)
    # The configured Claude model had no key, so the platform default served.
    assert "model=openai/gpt-6-sol" in caplog.text
    assert "claude" not in caplog.text
