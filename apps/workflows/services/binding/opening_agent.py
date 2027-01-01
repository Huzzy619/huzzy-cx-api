"""Which AI agent should answer when a workflow is attached to a call."""

from uuid import UUID

from apps.voice_agents.models import VoiceAgentVersion
from apps.workflows.models import WorkflowDefinition


def opening_agent_version(
    *, organisation_id, workflow_definition_id
) -> VoiceAgentVersion | None:
    """The published agent of the first AI agent step.

    None when the path forks before an agent, or there is no live workflow: only
    the run itself can then tell, so the caller keeps its own choice.
    """

    definition = (
        WorkflowDefinition.objects.filter(
            pk=workflow_definition_id,
            organisation_id=organisation_id,
            status=WorkflowDefinition.Status.ACTIVE,
        )
        .select_related("active_version")
        .first()
    )
    if definition is None or definition.active_version is None:
        return None

    try:
        saved = UUID(_first_agent(definition.active_version.dag_json or {}))
    except ValueError:
        return None

    return VoiceAgentVersion.objects.filter(
        pk=saved,
        voice_agent__organisation_id=organisation_id,
        status=VoiceAgentVersion.Status.PUBLISHED,
    ).first()


def _first_agent(document: dict) -> str:
    """Follow the only path from the start until an AI agent that takes calls."""

    steps = {node["id"]: node.get("data") or {} for node in document.get("nodes") or []}
    current = next(
        (key for key, data in steps.items() if data.get("kind") == "trigger"), None
    )
    seen = set()
    while current in steps and current not in seen:
        seen.add(current)
        config = steps[current].get("config") or {}

        if steps[current].get("kind") == "agent":
            channel = config.get("channel") or "voice"
            return (
                str(config.get("agent_version_id") or "") if channel == "voice" else ""
            )

        targets = [
            edge.get("target")
            for edge in document.get("edges") or []
            if edge.get("source") == current
        ]

        current = targets[0] if len(targets) == 1 else None

    return ""
