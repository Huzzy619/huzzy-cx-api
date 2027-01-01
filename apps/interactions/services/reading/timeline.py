"""One ordered timeline per conversation (S29 · INS-30/32), secrets redacted."""

from datetime import datetime
from typing import Any

from apps.common.redaction import redact
from apps.interactions.models import (
    Interaction,
    InteractionAssignment,
    InteractionEvent,
)
from apps.interactions.services.reading.access import interaction_tool_calls
from apps.voice_agents.models import VoiceSession

TOOL_PROVENANCE = {"succeeded": "verified", "failed": "failed"}

# A handover check runs after each caller turn and decides whether the AI keeps
# the call. Its "route" says what it decided.
ROUTE_TEXT = {
    "continue": "stayed with the AI agent",
    "handoff": "chose a person",
}
# What came of a "handoff" decision, once the queue was asked for a person.
HANDOFF_TEXT = {
    "AGENT_RESERVED": "handed over to a person",
    "OVERFLOW": "chose a person, but no one was free",
}
KEPT_BY_AI = "continue"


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
    """Everything that happened in a conversation, in order.

    It joins the call itself, the agent's decisions, tool calls, offers to people,
    events and supervisor actions. Each has its own table and none has the whole
    story.

    Sorting is by time, then by kind so "started" comes first, then by the agent's
    own order, since several decisions can share a time. Repeated "kept with the
    AI" checks are folded into one line.
    """

    start = interaction.started_at or interaction.created_at
    items: list[dict[str, Any]] = [
        _item("started", start, start, "Conversation started")
    ]

    if interaction.answered_at:
        items.append(_item("answered", interaction.answered_at, start, "Answered"))

    async for session in VoiceSession.objects.filter(interaction=interaction).order_by(
        "started_at"
    ):
        session_start = session.started_at or start
        for index, step in enumerate(session.decision_trace or []):
            if not isinstance(step, dict):
                continue

            item = _item(
                "ai",
                _step_time(step) or session_start,
                start,
                _step_text(step),
                provenance="ai",
                payload=redact(step),
            )

            item["order"] = index
            item["kept_by_ai"] = step.get("route") == KEPT_BY_AI
            items.append(item)

    for tool in await interaction_tool_calls(
        interaction.organisation_id, interaction.id
    ):
        items.append(
            _item(
                "tool",
                tool["created_at"],
                start,
                tool["tool_name"],
                provenance=TOOL_PROVENANCE.get(tool["status"], "pending"),
                payload={
                    "status": tool["raw_status"],
                    "result": redact(tool["result"] or {}),
                },
            )
        )

    async for assignment in (
        InteractionAssignment.objects.filter(interaction=interaction)
        .select_related("agent__membership__user", "queue")
        .order_by("created_at")
    ):
        agent = assignment.agent
        user = agent.membership.user if agent is not None else None
        name = (user.full_name or user.email) if user else "an agent"
        queue = assignment.queue.name if assignment.queue is not None else "the queue"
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
                payload=redact(event.payload),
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
    ordered = sorted(
        items,
        key=lambda item: (
            item["at_ms"] if item["at_ms"] is not None else 10**12,
            rank.get(item["kind"], 2),
            item.get("order", 0),
        ),
    )

    return _group_kept_checks(ordered)


def _step_time(step: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(step["at"])
    except KeyError, TypeError, ValueError:
        return None


def _step_text(step: dict) -> str:
    """A decision in plain words, from the first field that says something."""

    route = step.get("route")
    if route == "handoff" and step.get("outcome") in HANDOFF_TEXT:
        return f"Handover check: {HANDOFF_TEXT[step['outcome']]}"
    if isinstance(route, str) and route:
        return f"Handover check: {ROUTE_TEXT.get(route, route.replace('_', ' '))}"

    for key in ("summary", "handoff_reason", "reason", "exit_reason", "event"):
        value = step.get(key)
        if isinstance(value, str) and value.strip():
            return value.replace("_", " ")

    return "AI agent step"


def _group_kept_checks(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fold back-to-back "stayed with the AI" checks into one row.

    One runs after every caller turn, so a normal call has a dozen in a row;
    they are kept in the payload for the inspector.
    """

    grouped: list[dict[str, Any]] = []
    for item in items:
        kept = item.pop("kept_by_ai", False)
        previous = grouped[-1] if grouped else None
        if kept and previous is not None and previous.get("_checks") is not None:
            previous["_checks"].append(item["payload"])
            continue

        if kept:
            item["_checks"] = [item["payload"]]

        grouped.append(item)

    for item in grouped:
        checks = item.pop("_checks", None)
        if checks is not None and len(checks) > 1:
            item["text"] = f"Handover checks: {ROUTE_TEXT[KEPT_BY_AI]} ({len(checks)})"
            item["payload"] = {"checks": checks}

    return grouped
