"""Read-only MCP tools for Platform Health."""

from dj_control_room_base.core.panel_tool import (
    PanelToolContext,
    PanelToolResult,
    ToolRegistry,
)

registry = ToolRegistry()


@registry.register(
    name="health_summary",
    scope="agent_health_summary",
    description="Summarise outbox, webhook, and stuck-dial health.",
    input_schema={
        "type": "object",
        "properties": {
            "org": {"type": "string", "description": "Organisation slug or UUID"},
        },
        "additionalProperties": False,
    },
)
def handle_health_summary(ctx: PanelToolContext) -> PanelToolResult:
    from . import services

    org_query = str((ctx.inputs or {}).get("org") or "").strip()
    org = services.resolve_org(org_query) if org_query else None
    if org_query and org is None:
        return PanelToolResult(
            success=False, message=f"Organisation not found: {org_query}", data={}
        )

    return PanelToolResult(
        success=True,
        message="Platform health summary loaded.",
        data={
            "organisation": org.slug if org else None,
            **services.health_metrics(org=org),
        },
    )
