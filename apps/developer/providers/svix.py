"""Svix Cloud adapter (the real provider)."""

from collections.abc import Iterable
from typing import Any

from django.conf import settings

from apps.developer.catalog import WebhookEventType
from apps.developer.ports import PortalSession, SentMessage, SvixNotConfiguredError


class SvixProvider:
    """Thin wrapper over the synchronous Svix client."""

    def __init__(self, *, auth_token: str | None = None, server_url: str | None = None):
        token = auth_token if auth_token is not None else settings.SVIX_AUTH_TOKEN
        if not token:
            raise SvixNotConfiguredError(
                "Svix is not configured. Set SVIX_AUTH_TOKEN to enable webhooks."
            )
        from svix.api import Svix, SvixOptions

        url = server_url if server_url is not None else settings.SVIX_SERVER_URL
        options = SvixOptions(server_url=url) if url else SvixOptions()
        self._client = Svix(token, options)

    def ensure_application(self, *, uid: str, name: str) -> str:
        from svix.api import ApplicationIn

        app = self._client.application.get_or_create(ApplicationIn(name=name, uid=uid))
        return app.id

    def ensure_event_types(self, event_types: Iterable[WebhookEventType]) -> list[str]:
        """Idempotently upsert the public catalog into the Svix environment."""

        from svix.api import EventTypeUpsertIn

        synced: list[str] = []
        for event in event_types:
            self._client.event_type.upsert(
                event.name,
                EventTypeUpsertIn(
                    description=event.description,
                    group_name=event.group,
                ),
            )
            synced.append(event.name)
        return synced

    def create_message(
        self,
        *,
        app_uid: str,
        event_type: str,
        payload: dict[str, Any],
        event_id: str,
        idempotency_key: str,
    ) -> SentMessage:
        from svix.api import MessageCreateOptions, MessageIn

        out = self._client.message.create(
            app_uid,
            MessageIn(
                event_type=event_type,
                event_id=event_id,
                payload=payload,
            ),
            MessageCreateOptions(idempotency_key=idempotency_key),
        )
        return SentMessage(message_id=out.id, event_id=event_id)

    def portal_session(
        self, *, app_uid: str, expiry_seconds: int = 3600
    ) -> PortalSession:
        from svix.api import AppPortalAccessIn

        out = self._client.authentication.app_portal_access(
            app_uid, AppPortalAccessIn(expiry=expiry_seconds)
        )
        return PortalSession(url=out.url, expires_in_seconds=expiry_seconds)
