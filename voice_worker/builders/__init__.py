"""Voice agent builders - map platform voice config to LiveKit components.

Package layout:
  constants.py  - defaults and shared constants
  context.py    - VoiceAgentContext
  utils.py      - shared mapping helpers
  pipeline/     - STT, LLM, TTS, turn handling, custom providers
  tools/        - platform function tools and knowledge search
  agent/        - instructions and config-driven Agent class
  session.py    - AgentSession assembly
  room.py       - RoomOptions
  factory.py    - VoiceAgentFactory facade

Imports that need LiveKit are resolved lazily so lightweight helpers
(welcome, utils, schemas) can be unit-tested without the Agents runtime.
"""

from typing import TYPE_CHECKING, Any

from voice_worker.builders.context import VoiceAgentContext
from voice_worker.config.schemas import AgentConfig, parse_agent_config

if TYPE_CHECKING:
    from voice_worker.builders import pipeline as _pipeline
    from voice_worker.builders.agent import prompting as _prompting
    from voice_worker.builders.agent.class_builder import (
        AgentClassBuilder,
        KoraVoiceAgent,
    )
    from voice_worker.builders.agent.instructions import InstructionsBuilder
    from voice_worker.builders.factory import VoiceAgentFactory
    from voice_worker.builders.room import RoomOptionsBuilder
    from voice_worker.builders.session import SessionBuilder
    from voice_worker.builders.tools import FunctionToolsBuilder

    ComposedPrompt = _prompting.ComposedPrompt
    compose_prompt = _prompting.compose_prompt
    compose_prompt_from_config = _prompting.compose_prompt_from_config
    LLMBuilder = _pipeline.LLMBuilder
    STTBuilder = _pipeline.STTBuilder
    TTSBuilder = _pipeline.TTSBuilder
    TurnHandlingBuilder = _pipeline.TurnHandlingBuilder

__all__ = [
    "AgentClassBuilder",
    "AgentConfig",
    "ComposedPrompt",
    "FunctionToolsBuilder",
    "InstructionsBuilder",
    "KoraVoiceAgent",
    "LLMBuilder",
    "RoomOptionsBuilder",
    "STTBuilder",
    "SessionBuilder",
    "TTSBuilder",
    "TurnHandlingBuilder",
    "VoiceAgentContext",
    "VoiceAgentFactory",
    "compose_prompt",
    "compose_prompt_from_config",
    "parse_agent_config",
]


def __getattr__(name: str) -> Any:
    """Import a builder when it is first used.

    Most builders need LiveKit. Loading them late lets the light helpers be used
    and tested without it.
    """

    if name in {"AgentClassBuilder", "KoraVoiceAgent"}:
        from voice_worker.builders.agent.class_builder import (
            AgentClassBuilder,
            KoraVoiceAgent,
        )

        return {
            "AgentClassBuilder": AgentClassBuilder,
            "KoraVoiceAgent": KoraVoiceAgent,
        }[name]

    if name == "InstructionsBuilder":
        from voice_worker.builders.agent.instructions import InstructionsBuilder

        return InstructionsBuilder

    if name in {"ComposedPrompt", "compose_prompt", "compose_prompt_from_config"}:
        from voice_worker.builders.agent import prompting

        return getattr(prompting, name)

    if name == "VoiceAgentFactory":
        from voice_worker.builders.factory import VoiceAgentFactory

        return VoiceAgentFactory

    if name in {"LLMBuilder", "STTBuilder", "TTSBuilder", "TurnHandlingBuilder"}:
        from voice_worker.builders import pipeline

        return getattr(pipeline, name)

    if name == "RoomOptionsBuilder":
        from voice_worker.builders.room import RoomOptionsBuilder

        return RoomOptionsBuilder

    if name == "SessionBuilder":
        from voice_worker.builders.session import SessionBuilder

        return SessionBuilder

    if name == "FunctionToolsBuilder":
        from voice_worker.builders.tools import FunctionToolsBuilder

        return FunctionToolsBuilder

    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
