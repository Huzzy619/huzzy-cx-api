"""SMS sender for development. It logs the text instead of sending it."""

import logging
import uuid
from collections import deque

from apps.notifications.messaging.sms.handlers.base_sender import BaseSMSSender

logger = logging.getLogger(__name__)

outbox: deque[tuple[str, str]] = deque(maxlen=200)


class ConsoleSMS(BaseSMSSender):
    name = "console"

    def send_sms(self, *, to: str, text: str) -> str:
        outbox.append((to, text))
        logger.info("console sms to=%s\n%s", to, text)
        return f"console-{uuid.uuid4()}"

    async def send_sms_async(self, *, to: str, text: str) -> str:
        return self.send_sms(to=to, text=text)
