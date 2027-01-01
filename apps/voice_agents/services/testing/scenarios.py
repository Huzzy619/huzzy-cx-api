"""Derive scenarios from sessions and export LiveKit-compatible YAML packs."""

from typing import Any
from uuid import UUID

import yaml

from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, ValidationError
from apps.interactions.models import Interaction, InteractionEvent
from apps.voice_agents.models import ChatTestThread, VoiceAgent, VoiceAgentScenarioGroup

BUILTIN_SCENARIOS = [
    {
        "id": "SCN_happy_path",
        "instructions": (
            "You are a polite customer calling about a simple account question. "
            "Accept a clear answer and end the call when resolved."
        ),
        "agent_expectations": (
            "The agent greets the caller, answers helpfully, and ends the interaction "
            "without unnecessary escalation."
        ),
    },
    {
        "id": "SCN_handoff",
        "instructions": (
            "You insist on speaking to a human agent after one short exchange. "
            "Do not accept only the AI assistant."
        ),
        "agent_expectations": (
            "The agent offers or performs a human handoff"
            " when the caller asks for a person."
        ),
    },
]


def ensure_builtin_scenarios(*, voice_agent: VoiceAgent) -> VoiceAgentScenarioGroup:
    """Sync helper — may create the builtin group; safe inside ``@atomic_core``."""

    existing = VoiceAgentScenarioGroup.objects.filter(
        voice_agent=voice_agent, is_builtin=True
    ).first()
    if existing is not None:
        return existing

    return VoiceAgentScenarioGroup.objects.create(
        organisation_id=voice_agent.organisation_id,
        voice_agent=voice_agent,
        name="Default scenarios",
        scenarios=list(BUILTIN_SCENARIOS),
        is_builtin=True,
    )


async def list_scenario_groups(
    *, voice_agent: VoiceAgent
) -> list[VoiceAgentScenarioGroup]:
    from asgiref.sync import sync_to_async

    await sync_to_async(ensure_builtin_scenarios, thread_sensitive=True)(
        voice_agent=voice_agent
    )

    return [
        group
        async for group in VoiceAgentScenarioGroup.objects.filter(
            voice_agent=voice_agent
        ).order_by("-is_builtin", "name")
    ]


def create_scenario_group(
    *, voice_agent: VoiceAgent, name: str, scenarios: list[dict]
) -> VoiceAgentScenarioGroup:
    """Sync helper for nesting inside another ``@atomic_core``."""

    if not name.strip():
        raise ValidationError("name is required.")
    if not scenarios:
        raise ValidationError("scenarios must not be empty.")

    return VoiceAgentScenarioGroup.objects.create(
        organisation_id=voice_agent.organisation_id,
        voice_agent=voice_agent,
        name=name.strip(),
        scenarios=scenarios,
        is_builtin=False,
    )


async def acreate_scenario_group(
    *, voice_agent: VoiceAgent, name: str, scenarios: list[dict]
) -> VoiceAgentScenarioGroup:
    if not name.strip():
        raise ValidationError("name is required.")
    if not scenarios:
        raise ValidationError("scenarios must not be empty.")

    return await VoiceAgentScenarioGroup.objects.acreate(
        organisation_id=voice_agent.organisation_id,
        voice_agent=voice_agent,
        name=name.strip(),
        scenarios=scenarios,
        is_builtin=False,
    )


def _session_context_text(interaction: Interaction) -> str:
    """What was said in a conversation, for drafting a test scenario from it.

    Falls back to the organisation's latest chat test when it has no events.
    """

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

    return create_scenario_group(
        voice_agent=voice_agent,
        name=group_name,
        scenarios=[scenario],
    )


async def export_scenarios_yaml(*, voice_agent: VoiceAgent) -> str:
    """One ``scenarios.yaml`` for ``lk agent simulate``.

    https://docs.livekit.io/testing/simulations/write-a-scenario/
    """

    # The worker reads this to know which agent a CLI simulation is for.
    userdata = {"kora": {"voice_agent_id": str(voice_agent.id)}}
    scenarios: list[dict[str, Any]] = []
    seen: set[str] = set()
    groups = VoiceAgentScenarioGroup.objects.filter(voice_agent=voice_agent).order_by(
        "-is_builtin", "name"
    )
    async for group in groups:
        for index, raw in enumerate(group.scenarios or [], start=1):
            if not isinstance(raw, dict):
                continue

            scenario_id = str(raw.get("id") or f"SCN_{group.id.hex[:8]}_{index}")
            if scenario_id in seen:
                scenario_id = f"{scenario_id}_{group.id.hex[:6]}"

            seen.add(scenario_id)

            scenarios.append(
                {
                    "id": scenario_id,
                    "label": str(raw.get("label") or f"{group.name} {index}"),
                    "instructions": raw.get("instructions") or "",
                    "agent_expectations": raw.get("agent_expectations") or "",
                    "userdata": userdata,
                }
            )

    # Suite scenarios (S31) export too, so the CLI path stays complete (STUDIO-34).
    from apps.voice_agents.models import VoiceAgentScenario

    async for row in VoiceAgentScenario.objects.filter(
        voice_agent=voice_agent
    ).order_by("name"):
        scenario_id = f"SCN_suite_{row.id.hex[:12]}"
        expectations = "; ".join(
            f"{key}: {value}" for key, value in (row.assertions or {}).items()
        )
        scenarios.append(
            {
                "id": scenario_id,
                "label": row.name,
                "instructions": (
                    f"{row.persona}\nGoal: {row.goal}\nOpen with: {row.opening}"
                ).strip(),
                "agent_expectations": expectations or "The agent helps the caller.",
                "userdata": userdata,
            }
        )

    payload = {
        "id": f"SCNG_{voice_agent.id.hex[:12]}",
        "name": voice_agent.name,
        "scenarios": scenarios,
    }

    return yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)


def parse_exported_yaml(document: str) -> dict:
    data = yaml.safe_load(document) or {}
    if not isinstance(data, dict) or "scenarios" not in data:
        raise ValidationError("Invalid scenarios.yaml: missing scenarios")

    return data
