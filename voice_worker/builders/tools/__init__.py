"""LiveKit tool builders backed by the Kora CX platform."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from voice_worker.builders.tools.functions import FunctionToolsBuilder
    from voice_worker.builders.tools.knowledge_base import build_knowledge_tool

__all__ = ["FunctionToolsBuilder", "build_knowledge_tool"]


def __getattr__(name: str) -> Any:
    if name == "FunctionToolsBuilder":
        from voice_worker.builders.tools.functions import FunctionToolsBuilder

        return FunctionToolsBuilder

    if name == "build_knowledge_tool":
        from voice_worker.builders.tools.knowledge_base import build_knowledge_tool

        return build_knowledge_tool

    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
