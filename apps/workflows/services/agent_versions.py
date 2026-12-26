"""Names the agent versions saved in a workflow, including ones no longer live."""

from uuid import UUID

from apps.voice_agents.models import VoiceAgentVersion


async def named_agent_versions(*, organisation_id, ids: list[UUID]) -> list[dict]:
    rows = VoiceAgentVersion.objects.filter(
        pk__in=ids, voice_agent__organisation_id=organisation_id
    ).select_related("voice_agent__active_version")
    return [
        {
            "version_id": str(row.id),
            "agent_id": str(row.voice_agent_id),
            "agent_name": row.voice_agent.name,
            "version": row.version,
            "status": row.status,
            "live_version_id": str(live.id) if live else None,
            "live_version": live.version if live else None,
        }
        async for row in rows
        for live in [row.voice_agent.active_version]
    ]
