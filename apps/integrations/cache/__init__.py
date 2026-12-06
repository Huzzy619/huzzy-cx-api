"""Integration setup reads: sources, their tools, knowledge sources, and the
agent template catalogue (which marks the mock tools an organisation has).

They share one generation per organisation, so any source, tool or knowledge
write refreshes them all.
"""

from apps.common.cache_layer import BaseCacheRepository, Scope
from apps.integrations.schemas import KnowledgeSourceRead, SourceRead, ToolRead


class _IntegrationsCache[T](BaseCacheRepository[T]):
    scope = Scope.ORG
    ttl = 600
    generation = "integrations"


class SourcesCache(_IntegrationsCache[list[SourceRead]]):
    domain = "integration-sources"
    schema = list[SourceRead]


class SourceToolsCache(_IntegrationsCache[list[ToolRead]]):
    domain = "integration-tools"  # ident: the source id
    schema = list[ToolRead]


class KnowledgeSourcesCache(_IntegrationsCache[list[KnowledgeSourceRead]]):
    """Document counts move while files are converted and indexed."""

    domain = "knowledge-sources"
    schema = list[KnowledgeSourceRead]
    ttl = 60


class AgentTemplatesCache(_IntegrationsCache[list[dict]]):
    domain = "agent-templates"


sources_cache = SourcesCache()
source_tools_cache = SourceToolsCache()
knowledge_sources_cache = KnowledgeSourcesCache()
agent_templates_cache = AgentTemplatesCache()


def integrations_changed(organisation_id) -> None:
    sources_cache.invalidate(scope_id=organisation_id)
