"""Route events to messaging actions.

Outbox events arrive through ``workers.outbox_tasks.handle_domain_event``.
Events that carry secrets use ``apublish_direct`` and skip the outbox table.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from functools import cache

from django.utils import timezone

from apps.notifications.messaging.listeners import (
    auth_listeners,
    billing_listeners,
    identity_listeners,
    reminders_listeners,
)

logger = logging.getLogger(__name__)


@cache
def get_routing_actions() -> dict[str, Callable[[dict], Awaitable[None]]]:
    actions: dict[str, Callable[[dict], Awaitable[None]]] = {}
    for module in (
        auth_listeners,
        identity_listeners,
        billing_listeners,
        reminders_listeners,
    ):
        actions.update(module.get_routing_actions())
    return actions


def handles(event_type: str) -> bool:
    return event_type in get_routing_actions()


async def dispatch_event(envelope: dict) -> bool:
    action = get_routing_actions().get(str(envelope.get("event_type") or ""))
    if action is None:
        return False
    await action(envelope)
    return True


async def apublish_direct(
    event_type: str, payload: dict, *, organisation_id=None
) -> bool:
    """Run a messaging action now, without persisting the payload.

    Call it after commit, never inside a core.
    """

    envelope = {
        "event_id": str(uuid.uuid4()),
        "event_type": event_type,
        "organisation_id": str(organisation_id) if organisation_id else None,
        "occurred_at": timezone.now().isoformat(),
        "payload": payload,
    }
    try:
        return await dispatch_event(envelope)
    except Exception:  # noqa: BLE001
        logger.exception("messaging action failed event_type=%s", event_type)
        return False
