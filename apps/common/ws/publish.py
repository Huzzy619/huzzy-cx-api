"""One way to publish a workspace frame: stamp, buffer for resume, send.

Live updates are best effort: a failure is logged and never blocks the caller.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

from apps.common.ws import buffer

logger = logging.getLogger(__name__)


def _message(wire: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "workspace.frame",
        "frame": wire["type"],
        "payload": wire["payload"],
        "id": wire["id"],
        "ts": wire["ts"],
    }


async def apublish(group: str, frame: str, payload: dict[str, Any]) -> None:
    layer = get_channel_layer()
    if layer is None:
        return

    wire = buffer.stamp(frame, payload)
    await asyncio.to_thread(buffer.append, group, wire)

    try:
        await layer.group_send(group, _message(wire))
    except Exception:  # noqa: BLE001 - live updates are best effort
        logger.exception("Failed to publish workspace frame %s", frame)


def publish(group: str, frame: str, payload: dict[str, Any]) -> None:
    layer = get_channel_layer()
    if layer is None:
        return

    wire = buffer.stamp(frame, payload)
    buffer.append(group, wire)

    try:
        async_to_sync(layer.group_send)(group, _message(wire))
    except Exception:  # noqa: BLE001 - live updates are best effort
        logger.exception("Failed to publish workspace frame %s", frame)
