"""Screen-pop for the escalation desk. No secrets leave this payload."""

from __future__ import annotations

import logging
from typing import Any

from channels.layers import get_channel_layer

logger = logging.getLogger(__name__)

_SECRET_KEYS = {
    "password",
    "secret",
    "token",
    "authorization",
    "api_key",
    "client_secret",
    "access_token",
}


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _redact(item)
            for key, item in value.items()
            if key.lower() not in _SECRET_KEYS
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


async def build_screen_pop(interaction) -> dict:
    from apps.integrations.models import ToolInvocation
    from apps.voice_agents.models import VoiceSession

    tools = [
        row
        async for row in ToolInvocation.objects.filter(
            interaction=interaction
        ).order_by("-created_at")[:8]
    ]
    session = await (
        VoiceSession.objects.filter(interaction=interaction)
        .order_by("-started_at")
        .afirst()
    )
    trace = list(session.decision_trace or [])[-5:] if session else []
    return {
        "interaction_id": str(interaction.id),
        "status": interaction.status,
        "from_number": interaction.from_number,
        "customer_ref": interaction.customer_ref,
        "customer_verified": bool(interaction.customer_verified),
        "queue_id": str(interaction.queue_id) if interaction.queue_id else None,
        "room_name": session.room_name if session else "",
        "tools": [
            {
                "tool_name": row.tool_name,
                "status": row.status,
                "summary": _redact(row.result_summary),
            }
            for row in tools
        ],
        "decision_trace": trace,
    }


async def publish_workspace_frame(
    *,
    organisation_id,
    frame: str,
    payload: dict,
    agent_id=None,
    user_id=None,
) -> None:
    """Desk frames only. SMS and email are not sent on this socket."""

    channel_layer = get_channel_layer()
    if channel_layer is None:
        return
    if user_id:
        group = f"user.{user_id}.workspace"
    elif agent_id:
        group = f"agent.{agent_id}.workspace"
    else:
        group = f"org.{organisation_id}.workspace"
    message = {"type": "workspace.frame", "frame": frame, "payload": payload}
    try:
        await channel_layer.group_send(group, message)
    except Exception:
        logger.exception("Failed to publish workspace frame %s", frame)
