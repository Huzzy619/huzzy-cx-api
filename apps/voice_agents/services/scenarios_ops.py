"""Derive scenarios from sessions and export LiveKit-compatible YAML packs."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import yaml

from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.interactions.models import Interaction, InteractionEvent
from apps.voice_agents.models import ChatTestThread, VoiceAgent, VoiceAgentScenarioGroup
from apps.voice_agents.services.cloud_simulations import create_scenario_group


def _session_context_text(interaction: Interaction) -> str:
    events = InteractionEvent.objects.filter(interaction=interaction).order_by(
        "occurred_at"
    )[:50]
    lines: list[str] = []
    for ev in events:
        payload = ev.payload if isinstance(ev.payload, dict) else {}
        snippet = (
            payload.get("text")
            or payload.get("message")
            or payload.get("transcript")
            or ev.event_type
        )
        lines.append(f"{ev.event_type}: {snippet}")
    if lines:
        return "\n".join(lines)[:4000]

    # Fallback: latest chat-test thread for same org (heuristic only).
    thread = (
        ChatTestThread.objects.filter(organisation_id=interaction.organisation_id)
        .order_by("-updated_at")
        .first()
    )
    if thread and isinstance(thread.messages, list):
        parts = []
        for msg in thread.messages[-20:]:
            if isinstance(msg, dict):
                parts.append(f"{msg.get('role')}: {msg.get('content')}")
        return "\n".join(parts)[:4000]
    return ""


def heuristic_scenario_from_interaction(*, interaction: Interaction) -> dict:
    text = _session_context_text(interaction)
    preview = " ".join(text.split())[:280] if text else "Caller discusses their issue."
    return {
        "id": f"SCN_from_{str(interaction.id).replace('-', '')[:12]}",
        "instructions": (
            f"You are a customer replaying a past conversation. Context: {preview}"
        ),
        "agent_expectations": (
            "The agent greets the caller, addresses the issue helpfully, "
            "and offers handoff when appropriate."
        ),
    }


@atomic_core
def derive_scenario_from_session(
    *,
    voice_agent: VoiceAgent,
    interaction_id: UUID,
    name: str = "",
) -> VoiceAgentScenarioGroup:
    interaction = Interaction.objects.filter(
        organisation_id=voice_agent.organisation_id, id=interaction_id
    ).first()
    if interaction is None:
        raise NotFoundError("Interaction not found.")

    scenario = heuristic_scenario_from_interaction(interaction=interaction)
    group_name = (name or "").strip() or f"From session {str(interaction.id)[:8]}"
    return create_scenario_group.sync(
        voice_agent=voice_agent,
        name=group_name,
        scenarios=[scenario],
    )


async def export_scenarios_yaml(*, voice_agent: VoiceAgent) -> str:
    """Export all scenario groups as LiveKit-shaped YAML."""

    groups = VoiceAgentScenarioGroup.objects.filter(voice_agent=voice_agent).order_by(
        "-is_builtin", "name"
    )
    payload: dict[str, Any] = {"scenario_groups": []}
    async for group in groups:
        scenarios = []
        for raw in group.scenarios or []:
            if not isinstance(raw, dict):
                continue
            scenarios.append(
                {
                    "id": raw.get("id") or f"SCN_{group.id.hex[:8]}",
                    "instructions": raw.get("instructions") or "",
                    "agent_expectations": raw.get("agent_expectations") or "",
                }
            )
        payload["scenario_groups"].append(
            {
                "id": f"SCNG_{group.id.hex[:12]}",
                "name": group.name,
                "scenarios": scenarios,
            }
        )
    return yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)


def parse_exported_yaml(document: str) -> dict:
    data = yaml.safe_load(document) or {}
    if not isinstance(data, dict) or "scenario_groups" not in data:
        raise ValidationError("Invalid scenarios.yaml: missing scenario_groups")
    return data
