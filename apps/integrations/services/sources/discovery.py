"""Deterministic tool proposals from an OpenAPI document or MCP tools/list.

The assistant names each operation and classifies it. It does not publish a
tool and it does not invent a transport.
"""

import re
from dataclasses import dataclass, field
from typing import Any

from apps.integrations.models import IntegrationSource, ToolDefinition

_HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head"}
_HIGH_RISK_WORDS = frozenset(
    {"payment", "pay", "transfer", "refund", "delete", "remove"}
)
_IDV_WORDS = frozenset({"transaction", "customer", "account", "balance", "statement"})
# OpenAPI vendor extensions that state the classification outright.
TIER_EXTENSION = "x-kora-action-tier"
IDV_EXTENSION = "x-kora-requires-idv"
_TIERS = {
    "read": ToolDefinition.ActionTier.READ,
    "write": ToolDefinition.ActionTier.WRITE,
    "high_risk": ToolDefinition.ActionTier.HIGH_RISK,
}
_SPEECH_LIMIT = 240


@dataclass
class DiscoveredTool:
    name: str
    description: str
    speech_hint: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] = field(default_factory=dict)
    http_method: str = ""
    http_path: str = ""
    mcp_tool_name: str = ""
    action_tier: str = ToolDefinition.ActionTier.READ
    requires_idv: bool = False
    status: str = ToolDefinition.Status.PROPOSED


def discover_openapi(spec: dict[str, Any]) -> list[DiscoveredTool]:
    """List the operations in an OpenAPI file as tools.

    The risk tier is guessed from the method and name, unless the file states one.
    Parts of the file that are not shaped as expected are skipped.
    """

    tools: list[DiscoveredTool] = []
    paths = spec.get("paths") or {}
    if not isinstance(paths, dict):
        return tools

    for path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        for method, operation in path_item.items():
            if method.lower() not in _HTTP_METHODS or not isinstance(operation, dict):
                continue

            name = str(operation.get("operationId") or _fallback_name(method, path))
            description = str(
                operation.get("summary") or operation.get("description") or name
            )
            input_schema = _input_schema(operation)
            output_schema = _output_schema(operation)

            tier, status = _tier(
                method=method,
                name=name,
                path=str(path),
                read_only=_is_read_http(method),
            )

            tier = _stated_tier(operation) or tier
            stated_idv = operation.get(IDV_EXTENSION)
            tools.append(
                DiscoveredTool(
                    name=name[:128],
                    description=description,
                    speech_hint=_speech(description),
                    input_schema=input_schema,
                    output_schema=output_schema,
                    http_method=method.upper(),
                    http_path=str(path),
                    action_tier=tier,
                    requires_idv=stated_idv
                    if isinstance(stated_idv, bool)
                    else _needs_idv(name=name, path=str(path), inputs=input_schema),
                    status=status,
                )
            )

    return tools


def _stated_tier(operation: dict[str, Any]) -> str | None:
    value = str(operation.get(TIER_EXTENSION) or "").strip().lower()
    return _TIERS.get(value.replace("-", "_"))


def discover_mcp(tools: list[dict[str, Any]]) -> list[DiscoveredTool]:
    """List an MCP server's tools.

    A tool the server marks read-only is put in the read tier. Every tool is only
    proposed until a person accepts it.
    """

    discovered: list[DiscoveredTool] = []
    for tool in tools:
        if not isinstance(tool, dict) or not tool.get("name"):
            continue

        name = str(tool["name"])[:128]
        description = str(tool.get("description") or name)
        input_schema = tool.get("inputSchema") or {"type": "object"}
        if not isinstance(input_schema, dict):
            input_schema = {"type": "object"}

        annotations = tool.get("annotations") or {}
        read_only = bool(annotations.get("readOnlyHint"))
        tier, status = _tier(
            method="",
            name=name,
            path=name,
            read_only=read_only,
        )

        discovered.append(
            DiscoveredTool(
                name=name,
                description=description,
                speech_hint=_speech(description),
                input_schema=input_schema,
                mcp_tool_name=name,
                action_tier=tier,
                requires_idv=_needs_idv(name=name, path=name, inputs=input_schema),
                status=status,
            )
        )

    return discovered


def sync_catalog(
    source: IntegrationSource, discovered: list[DiscoveredTool]
) -> list[ToolDefinition]:
    """Refresh the catalog. Enabled read tools keep their id and status."""

    by_name = {item.name: item for item in discovered}
    existing = {tool.name: tool for tool in source.tools.all()}
    saved: list[ToolDefinition] = []
    for name, tool in existing.items():
        found = by_name.pop(name, None)
        if found is None:
            if tool.status != ToolDefinition.Status.DISABLED:
                tool.status = ToolDefinition.Status.DISABLED
                tool.save(update_fields=["status", "updated_at"])

            saved.append(tool)
            continue

        _apply(tool, found, preserve_enabled=True)
        tool.save()
        saved.append(tool)

    for found in by_name.values():
        tool = ToolDefinition(
            organisation=source.organisation,
            source=source,
            proposed_by=ToolDefinition.ProposedBy.ASSISTANT,
        )

        _apply(tool, found, preserve_enabled=False)
        tool.save()
        saved.append(tool)

    return saved


def _apply(
    tool: ToolDefinition, found: DiscoveredTool, *, preserve_enabled: bool
) -> None:
    tool.name = found.name
    tool.description = found.description
    tool.speech_hint = found.speech_hint
    tool.input_schema = found.input_schema
    tool.output_schema = found.output_schema
    tool.http_method = found.http_method
    tool.http_path = found.http_path
    tool.mcp_tool_name = found.mcp_tool_name
    if not tool.classification_locked:
        tool.requires_idv = found.requires_idv
        tool.action_tier = found.action_tier

    if (
        preserve_enabled
        and tool.status == ToolDefinition.Status.ENABLED
        and tool.action_tier
        in {
            ToolDefinition.ActionTier.READ,
            ToolDefinition.ActionTier.WRITE,
            ToolDefinition.ActionTier.HIGH_RISK,
        }
    ):
        return

    if tool.status == ToolDefinition.Status.DISABLED and tool.pk:
        return

    tool.status = found.status


def _is_read_http(method: str) -> bool:
    return method.lower() in {"get", "head"}


def _words(*parts: str) -> set[str]:
    """Lower-case words from names and paths: getAccountBalance, /v1/refunds."""

    text = " ".join(parts)
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    words = {w for w in re.split(r"[^A-Za-z0-9]+", text.lower()) if w}

    # Plurals count: /refunds is about refunds.
    return words | {w[:-1] for w in words if w.endswith("s") and len(w) > 3}


def _tier(*, method: str, name: str, path: str, read_only: bool) -> tuple[str, str]:
    if read_only:
        return ToolDefinition.ActionTier.READ, ToolDefinition.Status.PROPOSED

    if method.lower() == "delete" or _words(name, path) & _HIGH_RISK_WORDS:
        return (
            ToolDefinition.ActionTier.HIGH_RISK,
            ToolDefinition.Status.PROPOSED,
        )

    return ToolDefinition.ActionTier.WRITE, ToolDefinition.Status.PROPOSED


def _needs_idv(*, name: str, path: str, inputs: dict) -> bool:
    """Whether a call is about one customer's data.

    Judged from what the caller must supply (path and parameters), not from
    the response: a status endpoint that happens to return an ``account_id``
    does not need the caller verified.
    """

    lowered = name.lower()
    if lowered == "health" or path.rstrip("/").endswith("/health"):
        return False

    properties = (inputs or {}).get("properties") or {}
    return bool(_words(path, *map(str, properties)) & _IDV_WORDS)


def _speech(description: str) -> str:
    text = " ".join(description.split())
    return text[:_SPEECH_LIMIT]


def _fallback_name(method: str, path: str) -> str:
    slug = path.strip("/").replace("/", "_").replace("{", "").replace("}", "")
    return f"{method.lower()}_{slug or 'root'}"[:128]


def _input_schema(operation: dict[str, Any]) -> dict[str, Any]:
    """Merge an operation's parameters and JSON body into one flat schema.

    The model fills in one set of arguments. When both have the same name, the body
    wins.
    """

    properties: dict[str, Any] = {}
    required: list[str] = []
    for param in operation.get("parameters") or []:
        if not isinstance(param, dict) or not param.get("name"):
            continue

        name = str(param["name"])
        schema = param.get("schema") or {"type": "string"}
        if not isinstance(schema, dict):
            schema = {"type": "string"}

        properties[name] = schema

        if param.get("required"):
            required.append(name)

    body = (
        (operation.get("requestBody") or {})
        .get("content", {})
        .get("application/json", {})
        .get("schema")
    )
    if isinstance(body, dict):
        for name, schema in (body.get("properties") or {}).items():
            properties[str(name)] = schema if isinstance(schema, dict) else {}
        required.extend(str(item) for item in body.get("required") or [])

    return {
        "type": "object",
        "properties": properties,
        "required": list(dict.fromkeys(required)),
    }


def _output_schema(operation: dict[str, Any]) -> dict[str, Any]:
    responses = operation.get("responses") or {}
    ok = responses.get("200") or responses.get(200) or {}
    if not isinstance(ok, dict):
        return {}

    schema = ok.get("content", {}).get("application/json", {}).get("schema") or {}
    return schema if isinstance(schema, dict) else {}
