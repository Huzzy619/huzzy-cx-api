from __future__ import annotations

from django.conf import settings

from apps.notifications.messaging.push.handlers.console import ConsolePushHandler
from apps.notifications.messaging.push.handlers.firebase_push import (
    FirebasePushHandler,
)


class PushNotificationSenderFactory:
    @staticmethod
    def get_push_provider(provider: str | None = None):
        provider = provider or getattr(settings, "PUSH_PROVIDER", "") or "auto"
        provider = provider.lower()
        if provider == "auto":
            configured = bool(getattr(settings, "FCM_JSON_STR", ""))
            provider = "firebase" if configured else "console"
        match provider:
            case "firebase":
                return FirebasePushHandler()
            case "console":
                return ConsolePushHandler()
            case _:
                raise NotImplementedError(f"Unknown push provider: {provider}")
