"""Platform knowledge search used by the LiveKit knowledge tool."""

import asyncio
from typing import Any

from voice_worker.builders.context import VoiceAgentContext
from voice_worker.builders.tools.idempotency import idempotency_key


async def search_with_status_update(
    session: Any, ctx: VoiceAgentContext, query: str
) -> dict[str, Any]:
    """Search the KB; speak a brief status update if the call is slow."""

    async def _speak_status_update(delay: float = 1.0) -> None:
        await asyncio.sleep(delay)
        await session.generate_reply(
            instructions=(
                f'You are searching the knowledge base for "{query}" but it is '
                "taking a little while. Briefly update the caller on your progress."
            )
        )

    task = asyncio.create_task(_speak_status_update())
    try:
        return await ctx.client.search_knowledge(
            voice_session_id=ctx.voice_session_id,
            query=query,
            idempotency_key=idempotency_key("knowledge"),
            sub_agent=ctx.scope.sub_agent,
        )
    finally:
        task.cancel()
