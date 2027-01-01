"""WhatsApp sender for development. It logs the message instead of sending it."""

import logging
import uuid
from collections import deque

logger = logging.getLogger(__name__)

outbox: deque[tuple[str, str]] = deque(maxlen=200)


class ConsoleWhatsAppSender:
    name = "console"

    def send_message(self, message: str, to: str) -> str:
        outbox.append((to, message))
        logger.info("console whatsapp to=%s\n%s", to, message)
        return f"console-{uuid.uuid4()}"

    async def asend_message(self, message: str, to: str) -> str:
        return self.send_message(message, to)
