"""Agent class builders."""

from typing import TYPE_CHECKING, Any

from voice_worker.builders.agent.welcome import speak_welcome

if TYPE_CHECKING:
    from voice_worker.builders.agent.class_builder import (
        AgentClassBuilder,
        KoraVoiceAgent,
    )

__all__ = ["AgentClassBuilder", "KoraVoiceAgent", "speak_welcome"]


def __getattr__(name: str) -> Any:
    if name in {"AgentClassBuilder", "KoraVoiceAgent"}:
        from voice_worker.builders.agent.class_builder import (
            AgentClassBuilder,
            KoraVoiceAgent,
        )

        return {
            "AgentClassBuilder": AgentClassBuilder,
            "KoraVoiceAgent": KoraVoiceAgent,
        }[name]

    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
