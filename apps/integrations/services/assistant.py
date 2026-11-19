"""Deterministic tool proposals from an OpenAPI document or MCP tools/list.

The assistant names each operation and classifies it. It does not publish a
tool and it does not invent a transport.
"""

import json
from dataclasses import dataclass, field
from typing import Any

from apps.integrations.models import IntegrationSource, ToolDefinition

_HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head"}
_HIGH_RISK_WORDS = ("payment", "transfer", "refund", "delete")
_IDV_WORDS = ("transaction", "customer", "account")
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
                    requires_idv=_needs_idv(
                        name=name,
                        path=str(path),
                        blob=_blob(input_schema, output_schema, path),
                    ),
                    status=status,
                )
            )
    return tools


def discover_mcp(tools: list[dict[str, Any]]) -> list[DiscoveredTool]:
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
                requires_idv=_needs_idv(
                    name=name,
                    path=name,
                    blob=_blob(input_schema, {}, name),
                ),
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
    tool.requires_idv = found.requires_idv
    tool.action_tier = found.action_tier
    if (
        preserve_enabled
        and tool.status == ToolDefinition.Status.ENABLED
        and found.action_tier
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


def _tier(*, method: str, name: str, path: str, read_only: bool) -> tuple[str, str]:
    if read_only:
        return ToolDefinition.ActionTier.READ, ToolDefinition.Status.PROPOSED
    blob = f"{name} {path} {method}".lower()
    if any(word in blob for word in _HIGH_RISK_WORDS):
        return (
            ToolDefinition.ActionTier.HIGH_RISK,
            ToolDefinition.Status.PROPOSED,
        )
    return ToolDefinition.ActionTier.WRITE, ToolDefinition.Status.PROPOSED


def _needs_idv(*, name: str, path: str, blob: str) -> bool:
    lowered = name.lower()
    if lowered == "health" or path.rstrip("/").endswith("/health"):
        return False
    return any(word in blob.lower() for word in _IDV_WORDS)


def _speech(description: str) -> str:
    text = " ".join(description.split())
    return text[:_SPEECH_LIMIT]


def _fallback_name(method: str, path: str) -> str:
    slug = path.strip("/").replace("/", "_").replace("{", "").replace("}", "")
    return f"{method.lower()}_{slug or 'root'}"[:128]


def _input_schema(operation: dict[str, Any]) -> dict[str, Any]:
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


def _blob(input_schema: dict, output_schema: dict, path: str) -> str:
    return " ".join(
        [
            path,
            json.dumps(input_schema, default=str),
            json.dumps(output_schema, default=str),
        ]
    )
