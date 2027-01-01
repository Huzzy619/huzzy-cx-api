"""Knowledge-base search tool backed by the Kora CX platform.

Retrieval and content approval live server-side, so the worker never holds a
vector-store credential. If the query takes too long the tool speaks a brief
status update (replicated from the reference voice stack).
"""

from typing import Any

from livekit.agents import RunContext, function_tool

from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.tools.knowledge_search import search_with_status_update


def build_knowledge_tool(ctx: VoiceAgentContext) -> Any:
    @function_tool(name="search_approved_knowledge")
    async def knowledge_search(run_context: RunContext, query: str) -> dict[str, Any]:
        """Search Kora CX's approved knowledge base for product, policy, or
        troubleshooting questions. Prefer this over guessing.

        Args:
            query: A descriptive search phrase.
        """

        return await search_with_status_update(run_context.session, ctx, query)

    return knowledge_search
