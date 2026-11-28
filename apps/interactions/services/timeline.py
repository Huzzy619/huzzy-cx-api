"""One ordered timeline per conversation (S29 · INS-30/32), secrets redacted."""

from datetime import datetime
from typing import Any

from apps.integrations.models import ToolInvocation
from apps.interactions.models import (
    Interaction,
    InteractionAssignment,
    InteractionEvent,
)
from apps.routing.screen_pop import _redact
from apps.voice_agents.models import VoiceSession

TOOL_PROVENANCE = {"success": "verified", "failed": "failed"}


def _item(
    kind, at, start, text, *, provenance="system", payload=None
) -> dict[str, Any]:
    return {
        "kind": kind,
        "at": at.isoformat() if at else None,
        # Milliseconds from the conversation start: one time axis for the replay.
        "at_ms": int((at - start).total_seconds() * 1000) if at and start else None,
        "text": text,
        "provenance": provenance,
        "payload": payload or {},
    }


async def build_timeline(interaction: Interaction) -> list[dict[str, Any]]:
    start = interaction.started_at or interaction.created_at
    items: list[dict[str, Any]] = [
        _item("started", start, start, "Conversation started")
    ]
    if interaction.answered_at:
        items.append(_item("answered", interaction.answered_at, start, "Answered"))

    async for session in VoiceSession.objects.filter(interaction=interaction).order_by(
        "started_at"
    ):
        # Trace steps have no time of their own; they follow the session start.
        for index, step in enumerate(session.decision_trace or []):
            if not isinstance(step, dict):
                continue
            text = next(
                (
                    str(step[key]).replace("_", " ")
                    for key in (
                        "summary",
                        "handoff_reason",
                        "reason",
                        "exit_reason",
                        "event",
                    )
                    if isinstance(step.get(key), str) and step[key].strip()
                ),
                "AI agent step",
            )
            item = _item(
                "ai",
                session.started_at or start,
                start,
                text,
                provenance="ai",
                payload=_redact(step),
            )
            item["order"] = index
            items.append(item)

    async for tool in ToolInvocation.objects.filter(interaction=interaction).order_by(
        "created_at"
    ):
        items.append(
            _item(
                "tool",
                tool.created_at,
                start,
                tool.tool_name,
                provenance=TOOL_PROVENANCE.get(tool.status, "pending"),
                payload={
                    "status": tool.status,
                    "result": _redact(tool.result_summary or {}),
                },
            )
        )

    async for assignment in (
        InteractionAssignment.objects.filter(interaction=interaction)
        .select_related("agent__membership__user", "queue")
        .order_by("created_at")
    ):
        user = assignment.agent.membership.user if assignment.agent_id else None
        name = (user.full_name or user.email) if user else "an agent"
        queue = assignment.queue.name if assignment.queue_id else "the queue"
        items.append(
            _item(
                "offered", assignment.created_at, start, f"Offered to {name} in {queue}"
            )
        )
        if assignment.assigned_at:
            items.append(
                _item("accepted", assignment.assigned_at, start, f"{name} took over")
            )
        if assignment.status in {"rejected", "timed_out"}:
            items.append(
                _item(
                    "declined",
                    assignment.ended_at or assignment.updated_at,
                    start,
                    f"{name}: {assignment.status.replace('_', ' ')}",
                )
            )

    async for event in InteractionEvent.objects.filter(
        interaction=interaction,
        source__in=[InteractionEvent.Source.AGENT, InteractionEvent.Source.WORKFLOW],
    ).order_by("received_at"):
        items.append(
            _item(
                "event",
                event.occurred_at or event.received_at,
                start,
                event.event_type.replace(".", " ").replace("_", " "),
                payload=_redact(event.payload),
            )
        )

    # Supervisor interventions (S26 · INT-81): one item per mode and one for the end.
    from apps.agents.models import SupervisorIntervention

    mode_text = {
        "monitor": "listened in",
        "whisper": "whispered to the agent",
        "barge": "joined the call (everyone hears them)",
        "takeover": "took over the call",
    }
    async for row in SupervisorIntervention.objects.filter(
        interaction=interaction
    ).select_related("supervisor"):
        who = row.supervisor.full_name or row.supervisor.email or "A supervisor"
        for entry in row.mode_history or []:
            at = datetime.fromisoformat(entry["at"])
            items.append(
                _item(
                    "intervention",
                    at,
                    start,
                    f"{who} {mode_text.get(entry['mode'], entry['mode'])}",
                    payload={"intervention_id": str(row.id), "mode": entry["mode"]},
                )
            )
        if row.ended_at:
            ended_text = (
                "intervention closed automatically"
                if row.ended_reason == "orphaned"
                else "intervention ended"
            )
            items.append(
                _item(
                    "intervention",
                    row.ended_at,
                    start,
                    f"{who}: {ended_text}",
                    payload={"intervention_id": str(row.id), "mode": "ended"},
                )
            )

    if interaction.ended_at:
        items.append(_item("ended", interaction.ended_at, start, "Conversation ended"))

    rank = {"started": 0, "answered": 1}
    return sorted(
        items,
        key=lambda item: (
            item["at_ms"] if item["at_ms"] is not None else 10**12,
            rank.get(item["kind"], 2),
            item.get("order", 0),
        ),
    )
