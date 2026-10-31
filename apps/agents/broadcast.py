"""WebSocket event broadcasting to agent dashboards.

Events are pushed to the ``org.{organisation_id}.agents`` channel group so any
supervisor/agent console can render them live. Broadcasting is best-effort: a
channel-layer failure must never break the interaction lifecycle.
"""

from __future__ import annotations

import logging
from typing import Any

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

logger = logging.getLogger(__name__)


def broadcast_agent_event(
    *,
    organisation_id,
    event_type: str,
    payload: dict[str, Any],
    agent_id=None,
) -> None:
    channel_layer = get_channel_layer()
    if channel_layer is None:
        return
    group = f"org.{organisation_id}.agents"
    message = {
        "type": "agent.event",
        "event_type": event_type,
        "agent_id": str(agent_id) if agent_id else None,
        "payload": payload,
    }
    try:
        async_to_sync(channel_layer.group_send)(group, message)
    except Exception:  # noqa: BLE001 - best-effort push
        logger.exception("Failed to broadcast %s", event_type)