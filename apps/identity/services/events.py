"""Emit account security events that trigger transactional messages."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from django.utils import timezone

from apps.common.outbox import awrite_outbox_event, write_outbox_event

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DirectEvent:
    """A message to send after the surrounding transaction commits."""

    event_type: str
    body: dict


def client_meta(request) -> dict:
    if request is None:
        return {"ip_address": "", "user_agent": ""}
    meta = getattr(request, "META", {}) or {}
    return {
        "ip_address": meta.get("REMOTE_ADDR") or "",
        "user_agent": meta.get("HTTP_USER_AGENT", "") or "",
    }


def _body(user, payload: dict | None, request) -> dict:
    return {
        "user_id": str(user.id),
        "occurred_at": timezone.now().isoformat(),
        **client_meta(request),
        **(payload or {}),
    }


def stage_user_event(
    user,
    event_type: str,
    payload: dict | None = None,
    *,
    organisation_id=None,
    request=None,
) -> DirectEvent | None:
    """Record an event from inside an ``atomic_core``.

    With an organisation the event is an outbox row in the caller's
    transaction. Without one it is returned so the caller can pass it to
    ``publish_staged`` after commit. Never put codes or tokens in ``payload``.
    """

    body = _body(user, payload, request)
    if organisation_id:
        write_outbox_event(
            organisation=organisation_id,
            aggregate_type="User",
            aggregate_id=user.id,
            event_type=event_type,
            payload=body,
        )
        return None
    return DirectEvent(event_type=event_type, body=body)


async def publish_staged(*events: DirectEvent | None) -> None:
    from apps.notifications.messaging.listeners.registry import apublish_direct

    for event in events:
        if event is not None:
            await apublish_direct(event.event_type, event.body)


async def emit_user_event(
    user,
    event_type: str,
    payload: dict | None = None,
    *,
    organisation_id=None,
    request=None,
) -> None:
    """Write an outbox row when there is an organisation, else send directly.

    Never put codes or tokens in ``payload``; use ``apublish_direct`` for those.
    """

    body = _body(user, payload, request)
    if organisation_id:
        await awrite_outbox_event(
            organisation=organisation_id,
            aggregate_type="User",
            aggregate_id=user.id,
            event_type=event_type,
            payload=body,
        )
        return
    await publish_staged(DirectEvent(event_type=event_type, body=body))
