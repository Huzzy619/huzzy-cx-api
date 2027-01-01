"""What the model is told about each bound integration tool."""

from apps.customers.services.memory import LOOK_UP_SPEC, LOOK_UP_TOOL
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


async def organisation_tool_specs(*, organisation_id, tools: list[str]) -> list[dict]:
    """Built-in tools the platform describes, not the voice worker."""

    from apps.voice_agents.services.tools.ticket_tool import (
        RAISE_TICKET,
        ticket_tool_spec,
    )

    specs = [LOOK_UP_SPEC] if LOOK_UP_TOOL in tools else []

    if RAISE_TICKET in tools:
        specs.append(await ticket_tool_spec(organisation_id=organisation_id))

    return specs


async def integration_verified_only(*, organisation_id, names: list[str]) -> set[str]:
    """The bound integration tools that need a verified caller."""

    from apps.integrations.services.tools.execute import tools_needing_verified

    rows = await _enabled(organisation_id, names)
    return await tools_needing_verified(organisation_id, rows)


async def integration_proof_only(*, organisation_id, names: list[str]) -> set[str]:
    """Of those, the ones a matching phone number is not enough for."""

    from apps.integrations.services.tools.execute import tools_needing_proof

    rows = await _enabled(organisation_id, names)
    return await tools_needing_proof(organisation_id, rows)


async def _enabled(organisation_id, names: list[str]) -> list[ToolDefinition]:
    if not names:
        return []
    return [
        row
        async for row in ToolDefinition.objects.filter(
            organisation_id=organisation_id,
            name__in=names,
            status=ToolDefinition.Status.ENABLED,
        )
    ]
