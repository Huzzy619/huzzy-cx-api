"""Emit account security events that trigger transactional messages."""

import logging
from dataclasses import dataclass

from django.utils import timezone

from apps.common.outbox import awrite_outbox_event, write_outbox_event
from apps.common.request_meta import RequestMeta

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DirectEvent:
    """A message to send after the surrounding transaction commits."""

    event_type: str
    body: dict


def client_fields(meta: RequestMeta | None) -> dict:
    """Where the caller came from, as message fields (blank when unknown)."""

    if meta is None:
        return {"ip_address": "", "user_agent": ""}
    return {"ip_address": meta.ip or "", "user_agent": meta.user_agent}


def _body(user, payload: dict | None, meta: RequestMeta | None) -> dict:
    return {
        "user_id": str(user.id),
        "occurred_at": timezone.now().isoformat(),
        **client_fields(meta),
        **(payload or {}),
    }


def stage_user_event(
    user,
    event_type: str,
    payload: dict | None = None,
    *,
    organisation_id=None,
    meta: RequestMeta | None = None,
) -> DirectEvent | None:
    """Record an event from inside an ``atomic_core``.

    With an organisation the event is an outbox row in the caller's
    transaction. Without one it is returned so the caller can pass it to
    ``publish_staged`` after commit. Never put codes or tokens in ``payload``.
    """

    body = _body(user, payload, meta)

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
    meta: RequestMeta | None = None,
) -> None:
    """Write an outbox row when there is an organisation, else send directly.

    Never put codes or tokens in ``payload``; use ``apublish_direct`` for those.
    """

    body = _body(user, payload, meta)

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
