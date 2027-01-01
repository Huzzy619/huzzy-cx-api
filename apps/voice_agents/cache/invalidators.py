"""Clears cached agent settings when an agent or one of its versions changes."""

from apps.common.cache_layer import invalidates_on
from apps.voice_agents.cache import voice_agents_changed
from apps.voice_agents.models import VoiceAgent, VoiceAgentVersion


@invalidates_on(VoiceAgent)
def voice_agent_changed(agent, *, deleted):
    voice_agents_changed(agent.organisation_id)


@invalidates_on(VoiceAgentVersion)
def voice_agent_version_changed(version, *, deleted):
    organisation_id = (
        VoiceAgent.super_objects.filter(pk=version.voice_agent_id)
        .values_list("organisation_id", flat=True)
        .first()
    )
    if organisation_id:
        voice_agents_changed(organisation_id)
