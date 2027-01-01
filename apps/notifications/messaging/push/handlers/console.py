"""Push sender for development. It logs the message instead of sending it."""

import logging
import uuid
from collections import deque
from typing import Any

from apps.notifications.messaging.notifications.schema import PushConfig

logger = logging.getLogger(__name__)

outbox: deque[tuple[list[str], PushConfig]] = deque(maxlen=200)
# Mobile pushes (PushDevice, PushMessage): kept for tests and local inspection.
sent: deque[tuple[Any, Any]] = deque(maxlen=200)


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

    def import_apns_token(
        self, apns_token: str, *, bundle_id: str, sandbox: bool
    ) -> str:
        return f"console-apns:{apns_token}"

    def send(self, device, message) -> str:
        sent.append((device, message))

        logger.info(
            "console push device=%s type=%s class=%s",
            device.pk,
            message.data.get("type"),
            message.push_class,
        )
        return f"console-{uuid.uuid4()}"
