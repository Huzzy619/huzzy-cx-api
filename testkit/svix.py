"""In-memory webhook dispatcher for tests and local development."""

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from apps.developer.catalog import WebhookEventType
from apps.developer.ports import (
    SentMessage,
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEndpointNotFoundError,
)


@dataclass
class RecordedMessage:
    app_uid: str
    event_type: str
    payload: dict[str, Any]
    event_id: str
    idempotency_key: str
    message_id: str


@dataclass
class FakeSvixProvider:
    """Records calls and honours idempotency keys like Svix does."""

    applications: dict[str, str] = field(default_factory=dict)
    messages: list[RecordedMessage] = field(default_factory=list)
    event_types: list[str] = field(default_factory=list)
    create_calls: int = 0
    # app_uid -> endpoint id -> endpoint; secrets and deliveries by endpoint id.
    endpoints: dict[str, dict[str, WebhookEndpoint]] = field(default_factory=dict)
    secrets: dict[str, str] = field(default_factory=dict)
    deliveries: dict[str, list[WebhookDelivery]] = field(default_factory=dict)
    retried: list[tuple[str, str]] = field(default_factory=list)
    fail_next_creates: int = 0
    _by_key: dict[str, RecordedMessage] = field(default_factory=dict)

    def ensure_application(self, *, uid: str, name: str) -> str:
        return self.applications.setdefault(uid, f"app_fake_{len(self.applications)}")

    def ensure_event_types(self, event_types: Iterable[WebhookEventType]) -> list[str]:
        synced = [event.name for event in event_types]
        self.event_types = synced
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
        self.create_calls += 1
        if self.fail_next_creates > 0:
            self.fail_next_creates -= 1
            raise RuntimeError("svix unavailable")

        existing = self._by_key.get(idempotency_key)
        if existing is not None:
            return SentMessage(message_id=existing.message_id, event_id=event_id)

        recorded = RecordedMessage(
            app_uid=app_uid,
            event_type=event_type,
            payload=payload,
            event_id=event_id,
            idempotency_key=idempotency_key,
            message_id=f"msg_fake_{len(self.messages) + 1}",
        )

        self._by_key[idempotency_key] = recorded
        self.messages.append(recorded)

        return SentMessage(message_id=recorded.message_id, event_id=event_id)

    def _owned(self, app_uid: str, endpoint_id: str) -> WebhookEndpoint:
        endpoint = self.endpoints.get(app_uid, {}).get(endpoint_id)
        if endpoint is None:
            raise WebhookEndpointNotFoundError("Webhook endpoint not found.")

        return endpoint

    def list_endpoints(self, *, app_uid: str) -> list[WebhookEndpoint]:
        return list(self.endpoints.get(app_uid, {}).values())

    def create_endpoint(
        self, *, app_uid: str, url: str, description: str, event_types: list[str]
    ) -> WebhookEndpoint:
        endpoint_id = f"ep_fake_{sum(map(len, self.endpoints.values())) + 1}"
        endpoint = WebhookEndpoint(
            id=endpoint_id,
            url=url,
            description=description,
            event_types=list(event_types),
            disabled=False,
        )

        self.endpoints.setdefault(app_uid, {})[endpoint_id] = endpoint
        self.secrets[endpoint_id] = f"whsec_fake_{endpoint_id}_1"

        return endpoint

    def update_endpoint(
        self, *, app_uid: str, endpoint_id: str, changes: dict[str, Any]
    ) -> WebhookEndpoint:
        updated = replace(self._owned(app_uid, endpoint_id), **changes)
        self.endpoints[app_uid][endpoint_id] = updated
        return updated

    def delete_endpoint(self, *, app_uid: str, endpoint_id: str) -> None:
        self._owned(app_uid, endpoint_id)
        del self.endpoints[app_uid][endpoint_id]

    def endpoint_secret(self, *, app_uid: str, endpoint_id: str) -> str:
        self._owned(app_uid, endpoint_id)
        return self.secrets[endpoint_id]

    def rotate_endpoint_secret(self, *, app_uid: str, endpoint_id: str) -> str:
        self._owned(app_uid, endpoint_id)
        version = int(self.secrets[endpoint_id].rsplit("_", 1)[1]) + 1
        self.secrets[endpoint_id] = f"whsec_fake_{endpoint_id}_{version}"

        return self.secrets[endpoint_id]

    def send_test_event(
        self, *, app_uid: str, endpoint_id: str, event_type: str
    ) -> str:
        self._owned(app_uid, endpoint_id)
        message_id = f"msg_test_{len(self.deliveries.get(endpoint_id, [])) + 1}"
        self.deliveries.setdefault(endpoint_id, []).append(
            WebhookDelivery(
                id=f"atmpt_{message_id}",
                message_id=message_id,
                event_type=event_type,
                status="succeeded",
                response_status_code=200,
                attempted_at=None,
            )
        )

        return message_id

    def list_deliveries(
        self, *, app_uid: str, endpoint_id: str, limit: int = 50
    ) -> list[WebhookDelivery]:
        self._owned(app_uid, endpoint_id)
        return self.deliveries.get(endpoint_id, [])[:limit]

    def retry_delivery(
        self, *, app_uid: str, endpoint_id: str, message_id: str
    ) -> None:
        self._owned(app_uid, endpoint_id)
        self.retried.append((endpoint_id, message_id))
