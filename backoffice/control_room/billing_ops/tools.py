"""Read-only MCP tools for Billing Ops."""

from dj_control_room_base.core.panel_tool import (
    PanelToolContext,
    PanelToolResult,
    ToolRegistry,
)

registry = ToolRegistry()


@registry.register(
    name="billing_summary",
    scope="agent_billing_summary",
    description="Summarise billing health, optionally filtered by organisation slug.",
    input_schema={
        "type": "object",
        "properties": {
            "org": {
                "type": "string",
                "description": "Optional organisation slug or UUID",
            }
        },
        "additionalProperties": False,
    },
)
def handle_billing_summary(ctx: PanelToolContext) -> PanelToolResult:
    from . import services

    org_query = str((ctx.inputs or {}).get("org") or "").strip()
    org = services.resolve_org(org_query) if org_query else None
    if org_query and org is None:
        return PanelToolResult(
            success=False, message=f"Organisation not found: {org_query}", data={}
        )

    metrics = services.billing_metrics(org=org)
    return PanelToolResult(
        success=True,
        message="Billing summary loaded.",
        data={
            "organisation": org.slug if org else None,
            **metrics,
        },
    )
