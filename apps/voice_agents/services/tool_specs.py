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
