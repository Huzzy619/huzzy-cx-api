"""Read-only MCP tools for Org Console."""

from dj_control_room_base.core.panel_tool import (
    PanelToolContext,
    PanelToolResult,
    ToolRegistry,
)

registry = ToolRegistry()


@registry.register(
    name="org_lookup",
    scope="agent_org_lookup",
    description="Look up organisations by slug, name, or UUID.",
    input_schema={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Slug, name substring, or organisation UUID",
            }
        },
        "required": ["query"],
        "additionalProperties": False,
    },
)
def handle_org_lookup(ctx: PanelToolContext) -> PanelToolResult:
    from . import services

    query = str((ctx.inputs or {}).get("query") or "").strip()
    if not query:
        return PanelToolResult(success=False, message="query is required", data={})

    orgs = list(services.search_organisations(query, limit=20))
    data = [
        {
            "id": str(o.id),
            "slug": o.slug,
            "name": o.name,
            "status": o.status,
            "country_code": o.country_code,
        }
        for o in orgs
    ]

    return PanelToolResult(
        success=True,
        message=f"Found {len(data)} organisation(s).",
        data={"organisations": data},
    )


@registry.register(
    name="interaction_lookup",
    scope="agent_interaction_lookup",
    description="Fetch an interaction investigation snapshot by UUID.",
    input_schema={
        "type": "object",
        "properties": {
            "interaction_id": {
                "type": "string",
                "description": "Interaction UUID",
            }
        },
        "required": ["interaction_id"],
        "additionalProperties": False,
    },
)
def handle_interaction_lookup(ctx: PanelToolContext) -> PanelToolResult:
    from . import services

    interaction_id = str((ctx.inputs or {}).get("interaction_id") or "").strip()
    interaction = services.find_interaction(interaction_id)
    if interaction is None:
        return PanelToolResult(
            success=False,
            message="Interaction not found.",
            data={},
        )

    payload = services.interaction_investigation(interaction)
    data = {
        "id": str(interaction.id),
        "organisation_slug": interaction.organisation.slug,
        "channel": interaction.channel,
        "direction": interaction.direction,
        "status": interaction.status,
        "session_count": len(payload["sessions"]),
        "routing_attempt_count": len(payload["routing_attempts"]),
        "tool_invocation_count": len(payload["tool_invocations"]),
        "recording_count": len(payload["recordings"]),
        "event_count": len(payload["events"]),
    }

    return PanelToolResult(
        success=True,
        message="Interaction snapshot loaded.",
        data=data,
    )
