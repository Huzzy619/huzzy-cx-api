"""Clears cached tools and knowledge when a source or action definition changes."""

from apps.actions.models import HighRiskActionDefinition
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


@invalidates_on(HighRiskActionDefinition)
def action_definition_changed(row, *, deleted):
    # The tool list shows whether a high-risk tool needs a verified caller,
    # which comes from its linked action definition.
    integrations_changed(row.organisation_id)
