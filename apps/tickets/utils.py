"""Shapes a connected tool for the help desk setup page."""

from apps.integrations.models import ToolDefinition


def tool_out(tool: ToolDefinition) -> dict:
    """A connected tool with its input fields, for mapping ticket fields to it."""

    schema = tool.input_schema or {}
    required = set(schema.get("required") or [])
    return {
        "id": tool.pk,
        "name": tool.display_name or tool.name,
        "source_name": tool.source.name,
        "fields": [
            {
                "name": name,
                "description": str((rule or {}).get("description") or ""),
                "required": name in required,
            }
            for name, rule in (schema.get("properties") or {}).items()
        ],
    }
