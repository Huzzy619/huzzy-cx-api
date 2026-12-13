"""What the model is told about each bound integration tool."""

from apps.integrations.models import ToolDefinition


async def integration_tool_specs(*, organisation_id, names: list[str]) -> list[dict]:
    if not names:
        return []
    rows = {
        row.name: row
        async for row in ToolDefinition.objects.filter(
            organisation_id=organisation_id,
            name__in=names,
            status=ToolDefinition.Status.ENABLED,
        )
    }
    return [
        {
            "name": name,
            "description": rows[name].description or f"Call the {name} integration.",
            "parameters": rows[name].input_schema
            or {"type": "object", "properties": {}},
        }
        for name in names
        if name in rows
    ]


async def integration_verified_only(*, organisation_id, names: list[str]) -> set[str]:
    """The bound integration tools that need a verified caller."""
    if not names:
        return set()
    from apps.integrations.services.execute import tools_needing_verified

    rows = [
        row
        async for row in ToolDefinition.objects.filter(
            organisation_id=organisation_id,
            name__in=names,
            status=ToolDefinition.Status.ENABLED,
        )
    ]
    return await tools_needing_verified(organisation_id, rows)
