"""Screen-pop for the escalation desk. No secrets leave this payload."""

import logging

from apps.common.redaction import redact
from apps.common.ws.publish import apublish

logger = logging.getLogger(__name__)


async def build_screen_pop(interaction) -> dict:
    """What the agent sees the moment a conversation reaches them."""

    from apps.connections.services.desk import who_is_this
    from apps.integrations.models import ToolInvocation
    from apps.interactions.models import Interaction
    from apps.routing.context import handoff_reason, verification_state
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
    recent = []

    if interaction.customer_id:
        recent = [
            {
                "id": str(row.id),
                "channel": row.channel,
                "status": row.status,
                "disposition_code": row.disposition_code,
                "started_at": row.started_at.isoformat() if row.started_at else None,
            }
            async for row in Interaction.objects.filter(
                organisation_id=interaction.organisation_id,
                customer_id=interaction.customer_id,
            )
            .exclude(pk=interaction.pk)
            .order_by("-created_at")[:3]
        ]

    return {
        "verification_state": await verification_state(interaction),
        "handoff_reason": handoff_reason(trace),
        "recent_interactions": recent,
        "interaction_id": str(interaction.id),
        "status": interaction.status,
        "from_number": interaction.from_number,
        "customer_ref": interaction.customer_ref,
        "person": await who_is_this(interaction),
        "customer_verified": bool(interaction.customer_verified),
        "queue_id": str(interaction.queue_id) if interaction.queue_id else None,
        "room_name": session.room_name if session else "",
        "tools": [
            {
                "tool_name": row.tool_name,
                "status": row.status,
                "summary": redact(row.result_summary),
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

    if user_id:
        group = f"user.{user_id}.workspace"
    elif agent_id:
        group = f"agent.{agent_id}.workspace"
    else:
        group = f"org.{organisation_id}.workspace"

    await apublish(group, frame, payload)
