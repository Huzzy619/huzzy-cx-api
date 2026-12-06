"""Workflow definitions as the Designer lists them."""

from apps.common.cache_layer import BaseCacheRepository, Scope


class _WorkflowCache[T](BaseCacheRepository[T]):
    scope = Scope.ORG
    ttl = 600
    generation = "workflows"


class WorkflowDefinitionsCache(_WorkflowCache[list[dict]]):
    domain = "workflow-definitions"


class WorkflowDefinitionCache(_WorkflowCache[dict]):
    domain = "workflow-definition"  # ident: the definition id


workflow_definitions_cache = WorkflowDefinitionsCache()
workflow_definition_cache = WorkflowDefinitionCache()


def workflows_changed(organisation_id) -> None:
    workflow_definitions_cache.invalidate(scope_id=organisation_id)
