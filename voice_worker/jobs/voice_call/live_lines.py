"""Send each final line of the call to Kora, for Ask Kora's live view (AK06).

Fire-and-forget: a line that fails to send is lost from the live view only;
the transcript is still written when the call ends.
"""

import asyncio
import logging
import time

from livekit.agents import AgentSession, ConversationItemAddedEvent
from livekit.agents.llm import ChatMessage

from voice_worker.clients.kora_client import KoraClient

logger = logging.getLogger(__name__)

ROLES = {"user", "assistant"}


def attach_live_lines(
    session: AgentSession, *, client: KoraClient, voice_session_id: str
) -> None:
    """Subscribe to finished turns (register before ``session.start``)."""

    sending: set[asyncio.Task] = set()

    async def send(role: str, text: str, spoken_at: float) -> None:
        try:
            await client.live_line(
                voice_session_id=voice_session_id,
                role=role,
                text=text,
                spoken_at=spoken_at,
            )
        except Exception:  # noqa: BLE001 - the live view never breaks the call
            logger.debug("live line not sent for %s", voice_session_id, exc_info=True)

    @session.on("conversation_item_added")
    def _on_item(ev: ConversationItemAddedEvent) -> None:
        item = ev.item
        if not isinstance(item, ChatMessage) or item.role not in ROLES:
            return

        text = (item.text_content or "").strip()
        if not text:
            return

        spoken_at = getattr(item, "created_at", None) or time.time()
        task = asyncio.create_task(send(item.role, text, spoken_at))
        sending.add(task)
        task.add_done_callback(sending.discard)
