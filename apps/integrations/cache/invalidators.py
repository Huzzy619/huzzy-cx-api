from apps.common.cache_layer import invalidates_on
from apps.integrations.cache import integrations_changed
from apps.integrations.models import (
    IntegrationSource,
    KnowledgeDocument,
    KnowledgeSource,
    ToolDefinition,
)


@invalidates_on(IntegrationSource, ToolDefinition, KnowledgeSource, KnowledgeDocument)
def integration_changed(row, *, deleted):
    integrations_changed(row.organisation_id)
