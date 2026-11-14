from __future__ import annotations

import logging
import uuid
from collections import deque

from apps.notifications.messaging.notifications.schema import PushConfig

logger = logging.getLogger(__name__)

outbox: deque[tuple[list[str], PushConfig]] = deque(maxlen=200)


class ConsolePushHandler:
    name = "console"

    def send_push_notification(
        self, fcm_tokens: list[str], push_notification: PushConfig
    ) -> list[str]:
        outbox.append((fcm_tokens, push_notification))
        logger.info(
            "console push devices=%s title=%s",
            len(fcm_tokens),
            push_notification.title,
        )
        return [f"console-{uuid.uuid4()}" for _ in fcm_tokens]
