from apps.common.base_repository import BaseRepository
from apps.integrations.models import SupportCase
from apps.integrations.repositories.knowledge import (
    KnowledgeDocumentRepository,
    KnowledgeSourceRepository,
    knowledge_document_repository,
    knowledge_source_repository,
)
from apps.integrations.repositories.source import (
    IntegrationSourceRepository,
    ToolDefinitionRepository,
    integration_source_repository,
    tool_definition_repository,
)


class SupportCaseRepository(BaseRepository[SupportCase]):
    model = SupportCase


support_case_repository = SupportCaseRepository()

__all__ = [
    "IntegrationSourceRepository",
    "KnowledgeDocumentRepository",
    "KnowledgeSourceRepository",
    "knowledge_document_repository",
    "knowledge_source_repository",
    "SupportCaseRepository",
    "ToolDefinitionRepository",
    "integration_source_repository",
    "support_case_repository",
    "tool_definition_repository",
]
