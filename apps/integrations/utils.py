"""Small helpers for integration HTTP views: permission gates and response shaping."""

from uuid import UUID

from apps.common.permissions import Permission
from apps.integrations.models import KnowledgeSource
from apps.integrations.schemas import KnowledgeSourceRead, SourceRead, ToolRead


def principal_organisation_id(principal) -> UUID | None:
    if not getattr(principal, "organisation_id", None):
        return None
    return UUID(str(principal.organisation_id))


def source_read(source) -> SourceRead:
    return SourceRead(
        id=source.id,
        name=source.name,
        source_type=source.source_type,
        status=source.status,
        auth_type=source.auth_type,
        base_url=source.base_url,
        mcp_server_url=source.mcp_server_url,
        last_error_class=source.last_error_class,
    )


async def tools_read(organisation_id, tools) -> list[ToolRead]:
    from apps.integrations.services.tools.execute import tools_needing_verified

    tools = list(tools)
    needed = await tools_needing_verified(organisation_id, tools)

    return [tool_read(tool, verified=tool.name in needed) for tool in tools]


def tool_read(tool, *, verified: bool | None = None) -> ToolRead:
    return ToolRead(
        id=tool.id,
        name=tool.name,
        description=tool.description,
        action_tier=tool.action_tier,
        status=tool.status,
        requires_idv=tool.requires_idv,
        speech_hint=tool.speech_hint,
        proposed_by=tool.proposed_by,
        http_method=tool.http_method,
        http_path=tool.http_path,
        mcp_tool_name=tool.mcp_tool_name,
        hra_code=tool.hra_code or "",
        requires_verified_customer=tool.requires_idv if verified is None else verified,
        classification_locked=tool.classification_locked,
        display_name=tool.display_name,
        summary=tool.summary,
    )


def can_list_knowledge(auth) -> None:
    if (
        auth.has_permission(Permission.WORKFLOWS_PUBLISH)
        or auth.has_permission(Permission.WORKFLOWS_READ)
        or auth.has_permission(Permission.VOICE_AGENTS_READ)
    ):
        return

    auth.require(Permission.WORKFLOWS_PUBLISH)


def knowledge_source_read(
    source: KnowledgeSource, *, document_count: int = 0, indexed_count: int = 0
) -> KnowledgeSourceRead:
    return KnowledgeSourceRead(
        id=source.id,
        name=source.name,
        description=source.description,
        status=source.status,
        last_error_class=source.last_error_class,
        document_count=document_count,
        indexed_count=indexed_count,
    )
