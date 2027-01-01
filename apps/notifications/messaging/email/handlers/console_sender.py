"""Email sender for development. It logs the email instead of sending it."""

import logging
import uuid
from collections import deque

from apps.notifications.messaging.email.handlers.base_sender import (
    BaseEmailSender,
    OutgoingEmail,
)

logger = logging.getLogger(__name__)

# Recent messages, for tests and the local stack.
outbox: deque[OutgoingEmail] = deque(maxlen=200)


class ConsoleEmailSender(BaseEmailSender):
    name = "console"

    def deliver(self, message: OutgoingEmail) -> str:
        outbox.append(message)

        logger.info(
            "console email to=%s subject=%s\n%s",
            ",".join(message.recipient_list),
            message.subject,
            message.text,
        )
        return f"console-{uuid.uuid4()}"

    async def adeliver(self, message: OutgoingEmail) -> str:
        return self.deliver(message)
