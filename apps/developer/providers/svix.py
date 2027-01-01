"""Svix Cloud adapter (the real provider).

Svix's own errors never reach customers: they become our error types with
plain messages, and the original goes to the log.
"""

import logging
from collections.abc import Iterable
from contextlib import contextmanager
from typing import Any

from django.conf import settings

from apps.developer.catalog import (
    PUBLIC_EVENT_NAMES,
    WebhookEventType,
    example_payload,
)
from apps.developer.ports import (
    DeliveryStatus,
    SentMessage,
    SvixNotConfiguredError,
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEndpointNotFoundError,
    WebhookRejectedError,
)

logger = logging.getLogger(__name__)

# Svix MessageStatus: 0 success, 1 pending, 2 fail, 3 sending, 4 cancelled.
DELIVERY_STATUS: dict[int, DeliveryStatus] = {
    0: "succeeded",
    1: "pending",
    2: "failed",
    3: "sending",
    4: "cancelled",
}
# A new secret replaces the old one at once; the old one keeps verifying for a day.
SECRET_GRACE_SECONDS = 24 * 60 * 60


@contextmanager
def _plain_errors():
    from svix.exceptions import HttpError, HTTPValidationError

    try:
        yield
    except HttpError as exc:
        logger.warning(
            "Webhook provider refused a request: %s %s", exc.status_code, exc.detail
        )

        if exc.status_code == 404:
            raise WebhookEndpointNotFoundError("Webhook endpoint not found.") from exc

        raise WebhookRejectedError(_customer_detail(exc.detail)) from exc
    except HTTPValidationError as exc:
        logger.warning("Webhook provider rejected the input: %s", exc)
        raise WebhookRejectedError("Check the endpoint URL and events.") from exc


def _customer_detail(detail: str) -> str:
    """Svix's messages are about the request, not about Svix; keep them unless empty."""

    text = (detail or "").strip()
    return (
        text
        if text and "svix" not in text.lower()
        else "The webhook endpoint was not accepted."
    )


def _event_schema(event: WebhookEventType) -> dict[str, Any]:
    return {
        "type": "object",
        "title": event.name,
        "description": event.description,
        "required": ["id", "type", "organisation_id", "occurred_at", "data"],
        "examples": [example_payload(event)],
    }


def _to_svix_filter(event_types: list[str]) -> list[str]:
    """Ours: empty means every event. Our Svix environment requires a filter,
    so "every event" is sent as the whole public catalog."""

    return list(event_types) or sorted(PUBLIC_EVENT_NAMES)


def _from_svix_filter(event_types: list[str] | None) -> list[str]:
    chosen = set(event_types or [])
    return [] if not chosen or chosen >= PUBLIC_EVENT_NAMES else sorted(chosen)


def _endpoint(out: Any) -> WebhookEndpoint:
    return WebhookEndpoint(
        id=out.id,
        url=out.url,
        description=out.description or "",
        event_types=_from_svix_filter(out.event_types),
        disabled=bool(out.disabled),
        created_at=out.created_at,
    )


def _delivery(out: Any) -> WebhookDelivery:
    message = getattr(out, "msg", None)
    return WebhookDelivery(
        id=out.id,
        message_id=out.msg_id,
        event_type=getattr(message, "event_type", "") or "",
        status=DELIVERY_STATUS.get(int(out.status), "pending"),
        response_status_code=int(out.response_status_code or 0),
        attempted_at=out.timestamp,
        response_duration_ms=int(out.response_duration_ms or 0),
    )


class SvixProvider:
    """Thin wrapper over the synchronous Svix client."""

    def __init__(self, *, auth_token: str | None = None, server_url: str | None = None):
        token = auth_token if auth_token is not None else settings.SVIX_AUTH_TOKEN
        if not token:
            raise SvixNotConfiguredError(
                "Webhook delivery is not set up for this deployment yet."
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
                    # Svix needs an example before it can send a test message.
                    schemas={"1": _event_schema(event)},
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

    def list_endpoints(self, *, app_uid: str) -> list[WebhookEndpoint]:
        from svix.api import EndpointListOptions

        with _plain_errors():
            page = self._client.endpoint.list(app_uid, EndpointListOptions(limit=250))

        return [_endpoint(out) for out in page.data]

    def create_endpoint(
        self, *, app_uid: str, url: str, description: str, event_types: list[str]
    ) -> WebhookEndpoint:
        from svix.api import EndpointIn

        with _plain_errors():
            out = self._client.endpoint.create(
                app_uid,
                EndpointIn(
                    url=url,
                    description=description,
                    event_types=_to_svix_filter(event_types),
                ),
            )

        return _endpoint(out)

    def update_endpoint(
        self, *, app_uid: str, endpoint_id: str, changes: dict[str, Any]
    ) -> WebhookEndpoint:
        from svix.api import EndpointPatch

        if "event_types" in changes:
            changes = {
                **changes,
                "event_types": _to_svix_filter(changes["event_types"]),
            }

        with _plain_errors():
            out = self._client.endpoint.patch(
                app_uid, endpoint_id, EndpointPatch(**changes)
            )

        return _endpoint(out)

    def delete_endpoint(self, *, app_uid: str, endpoint_id: str) -> None:
        with _plain_errors():
            self._client.endpoint.delete(app_uid, endpoint_id)

    def endpoint_secret(self, *, app_uid: str, endpoint_id: str) -> str:
        with _plain_errors():
            return self._client.endpoint.get_secret(app_uid, endpoint_id).key

    def rotate_endpoint_secret(self, *, app_uid: str, endpoint_id: str) -> str:
        from svix.api import EndpointSecretRotateIn

        with _plain_errors():
            self._client.endpoint.rotate_secret(
                app_uid,
                endpoint_id,
                EndpointSecretRotateIn(grace_period_seconds=SECRET_GRACE_SECONDS),
            )
            return self._client.endpoint.get_secret(app_uid, endpoint_id).key

    def send_test_event(
        self, *, app_uid: str, endpoint_id: str, event_type: str
    ) -> str:
        from svix.api import EventExampleIn

        with _plain_errors():
            out = self._client.endpoint.send_example(
                app_uid, endpoint_id, EventExampleIn(event_type=event_type)
            )

        return out.id

    def list_deliveries(
        self, *, app_uid: str, endpoint_id: str, limit: int = 50
    ) -> list[WebhookDelivery]:
        from svix.api import MessageAttemptListByEndpointOptions

        with _plain_errors():
            page = self._client.message_attempt.list_by_endpoint(
                app_uid,
                endpoint_id,
                MessageAttemptListByEndpointOptions(limit=limit, with_msg=True),
            )

        return [_delivery(out) for out in page.data]

    def retry_delivery(
        self, *, app_uid: str, endpoint_id: str, message_id: str
    ) -> None:
        with _plain_errors():
            self._client.message_attempt.resend(app_uid, message_id, endpoint_id)
