"""In-memory webhook dispatcher for tests and local development."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from apps.developer.catalog import WebhookEventType
from apps.developer.ports import PortalSession, SentMessage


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
    portal_calls: list[str] = field(default_factory=list)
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

    def portal_session(
        self, *, app_uid: str, expiry_seconds: int = 3600
    ) -> PortalSession:
        self.portal_calls.append(app_uid)
        return PortalSession(
            url=f"https://app.svix.test/login#key=portal-{app_uid}",
            expires_in_seconds=expiry_seconds,
        )
