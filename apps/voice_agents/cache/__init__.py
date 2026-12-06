"""Voice agents with their latest version (home page, Designer).

Listing agents costs one query per agent for its latest version, so the
hydrated list is worth keeping. Agents and versions share one generation.
"""

from apps.common.cache_layer import BaseCacheRepository, Scope
from apps.voice_agents.schemas import VoiceAgentRead


class _VoiceAgentsCache[T](BaseCacheRepository[T]):
    scope = Scope.ORG
    ttl = 600
    generation = "voice-agents"


class VoiceAgentsCache(_VoiceAgentsCache[list[VoiceAgentRead]]):
    domain = "voice-agents"
    schema = list[VoiceAgentRead]


class VoiceAgentCache(_VoiceAgentsCache[VoiceAgentRead]):
    domain = "voice-agent"  # ident: the agent id
    schema = VoiceAgentRead


voice_agents_cache = VoiceAgentsCache()
voice_agent_cache = VoiceAgentCache()


def voice_agents_changed(organisation_id) -> None:
    voice_agents_cache.invalidate(scope_id=organisation_id)
