"""REST and MCP transports. Credentials are attached here and nowhere else."""

import json
import time
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import httpx

from apps.common.db import release_db_connection
from apps.common.exceptions import PermissionDeniedError, ValidationError
from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.integrations.services.security.egress import (
    assert_egress_allowed,
    assert_same_host,
    guarded_client,
)
from apps.integrations.services.security.vault import aload_secret

_token_cache: dict[str, tuple[str, float]] = {}
_MCP_PROTOCOL = "2025-03-26"
# Non-path parameters travel as a JSON body for these methods, else as a query.
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


async def authorization_headers(source: IntegrationSource) -> dict[str, str]:
    """The sign-in headers for a source, from the vault."""

    if source.auth_type == IntegrationSource.AuthType.NONE:
        return {}
    if not source.vault_secret_ref:
        raise PermissionDeniedError("Integration credentials are missing.")

    secret = await aload_secret(
        organisation_id=source.organisation_id, ref=source.vault_secret_ref
    )

    if source.auth_type == IntegrationSource.AuthType.API_KEY:
        header = str(secret.get("header") or "X-Api-Key")
        return {header: str(secret.get("value") or "")}

    if source.auth_type == IntegrationSource.AuthType.BEARER:
        return {"Authorization": f"Bearer {secret.get('token') or ''}"}

    if source.auth_type == IntegrationSource.AuthType.OAUTH2_CLIENT_CREDENTIALS:
        token = await _client_credentials_token(source, secret)
        return {"Authorization": f"Bearer {token}"}

    raise ValidationError("Unsupported auth type.")


async def call_openapi(
    source: IntegrationSource,
    tool: ToolDefinition,
    parameters: dict[str, Any],
    *,
    trusted: frozenset[str] = frozenset(),
    idempotency_key: str = "",
) -> tuple[int, dict[str, Any]]:
    """``trusted`` names the parameters Kora filled in itself, never a model.

    Only those may be a web address.
    """

    await assert_egress_allowed(source.base_url)
    path = tool.http_path or "/"
    method = (tool.http_method or "GET").upper()
    remaining: dict[str, Any] = {}
    for key, value in parameters.items():
        if key not in trusted and _unsafe_parameter(value):
            raise ValidationError("Parameter value is not allowed.")

        token = "{" + key + "}"
        if token in path:
            path = path.replace(token, quote(str(value), safe=""))
        else:
            remaining[key] = value

    sends_body = method in _BODY_METHODS
    query = None if sends_body else (remaining or None)
    body = (remaining or None) if sends_body else None
    url = urljoin(source.base_url.rstrip("/") + "/", path.lstrip("/"))
    await assert_same_host(source.base_url, url)
    headers = {"Accept": "application/json", **await authorization_headers(source)}

    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key

    await release_db_connection()

    async with guarded_client(timeout=source.timeout_seconds) as client:
        response = await client.request(
            method,
            url,
            params=query,
            json=body,
            headers=headers,
        )

    return response.status_code, _json_body(response)


async def list_mcp_tools(source: IntegrationSource) -> list[dict[str, Any]]:
    payload = await _mcp_session(source)
    listed = await _rpc(source, "tools/list", {}, payload, request_id=2)
    result = listed.get("result") or {}
    tools = result.get("tools") or []
    if not isinstance(tools, list):
        raise ValidationError("MCP tools/list did not return tools.")

    return tools


async def call_mcp(
    source: IntegrationSource, tool: ToolDefinition, parameters: dict[str, Any]
) -> tuple[int, dict[str, Any]]:
    """Call a tool on an MCP server and answer as if it were an HTTP call.

    MCP reports failures inside a normal answer, so they are given a status here:
    502 when the call failed and 422 when the tool itself did.
    """

    session = await _mcp_session(source)
    name = tool.mcp_tool_name or tool.name
    payload = await _rpc(
        source,
        "tools/call",
        {"name": name, "arguments": parameters},
        session,
        request_id=3,
    )
    if payload.get("error"):
        return 502, {"error": "tool_failed"}

    result = payload.get("result") or {}
    if result.get("isError"):
        # The tool ran and said no. That is not a success.
        return 422, {"error": "tool_failed", "content": result.get("content") or []}
    if isinstance(result.get("structuredContent"), dict):
        return 200, result["structuredContent"]

    return 200, {"content": result.get("content") or []}


async def probe_health(source: IntegrationSource) -> httpx.Response:
    await assert_egress_allowed(source.base_url)
    url = urljoin(source.base_url.rstrip("/") + "/", "health")
    await assert_same_host(source.base_url, url)
    headers = await authorization_headers(source)
    await release_db_connection()

    async with guarded_client(timeout=source.timeout_seconds) as client:
        return await client.get(url, headers=headers)


async def fetch_document(source: IntegrationSource, url: str) -> dict[str, Any]:
    await assert_same_host(source.base_url or url, url)
    headers = await authorization_headers(source)
    await release_db_connection()

    async with guarded_client(timeout=source.timeout_seconds) as client:
        response = await client.get(url, headers=headers)

    if response.status_code in {401, 403}:
        raise PermissionDeniedError("Integration authentication failed.")
    if response.status_code >= 400:
        raise ValidationError("Integration spec could not be fetched.")
    if not (response.text or "").strip():
        raise ValidationError("Integration spec response was empty.")

    return parse_document(response.text)


def parse_document(text: str) -> dict[str, Any]:
    """Parse an OpenAPI 3.x document from JSON or YAML text."""

    if not (text or "").strip():
        raise ValidationError("OpenAPI document is empty.")

    loaded: Any

    try:
        loaded = json.loads(text)
    except json.JSONDecodeError:
        try:
            import yaml

            loaded = yaml.safe_load(text)
        except Exception as exc:  # noqa: BLE001 — surface as validation, not transport noise
            raise ValidationError(
                "OpenAPI document is not valid JSON or YAML."
            ) from exc

    if not isinstance(loaded, dict):
        raise ValidationError("OpenAPI document must be an object.")

    version = str(loaded.get("openapi") or "")
    if not version.startswith("3."):
        raise ValidationError("OpenAPI 3.x is required.")

    return loaded


async def _mcp_session(source: IntegrationSource) -> dict[str, str]:
    await assert_egress_allowed(source.mcp_server_url)

    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        **await authorization_headers(source),
    }

    response = await _post(
        source,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": _MCP_PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "kora-cx", "version": "1"},
            },
        },
        headers,
    )

    _decode_rpc(response)
    session_id = response.headers.get("mcp-session-id", "")
    if session_id:
        headers["Mcp-Session-Id"] = session_id

    await _post(
        source,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers,
    )

    return headers


async def _rpc(
    source: IntegrationSource,
    method: str,
    params: dict[str, Any],
    headers: dict[str, str],
    *,
    request_id: int,
) -> dict[str, Any]:
    response = await _post(
        source,
        {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
        headers,
    )
    return _decode_rpc(response)


async def _post(
    source: IntegrationSource, body: dict[str, Any], headers: dict[str, str]
) -> httpx.Response:
    await release_db_connection()

    async with guarded_client(timeout=source.timeout_seconds) as client:
        response = await client.post(source.mcp_server_url, json=body, headers=headers)

    if response.status_code in {401, 403}:
        raise PermissionDeniedError("Integration authentication failed.")
    if response.status_code >= 400 and response.status_code != 202:
        raise ValidationError("MCP request failed.")

    return response


def _decode_rpc(response: httpx.Response) -> dict[str, Any]:
    """Read an MCP answer sent as plain JSON or as an event stream.

    A stream may carry progress messages first, so the first block with a result or
    an error is used.
    """

    if not response.content:
        return {}

    content_type = response.headers.get("content-type", "")
    if "text/event-stream" in content_type:
        for block in response.text.split("\n\n"):
            data_lines = [
                line[5:].strip()
                for line in block.splitlines()
                if line.startswith("data:")
            ]
            if not data_lines:
                continue

            payload = json.loads("\n".join(data_lines))
            if isinstance(payload, dict) and (
                "result" in payload or "error" in payload
            ):
                return payload

        raise ValidationError("MCP stream did not include a response.")

    payload = response.json()
    if not isinstance(payload, dict):
        raise ValidationError("MCP response was not an object.")

    return payload


async def _client_credentials_token(
    source: IntegrationSource, secret: dict[str, Any]
) -> str:
    """An OAuth token for the source, reused until shortly before it expires.

    The cache lives in this process, so each worker gets its own token. The token
    address comes from the customer and is checked against private networks first.
    """

    cached = _token_cache.get(str(source.id))
    now = time.time()
    if cached and cached[1] > now + 5:
        return cached[0]

    token_url = str(secret.get("token_url") or "")
    await assert_egress_allowed(token_url)
    await release_db_connection()

    async with guarded_client(timeout=source.timeout_seconds) as client:
        response = await client.post(
            token_url,
            data={
                "grant_type": "client_credentials",
                "client_id": secret.get("client_id") or "",
                "client_secret": secret.get("client_secret") or "",
            },
        )

    if response.status_code in {401, 403}:
        raise PermissionDeniedError("Integration authentication failed.")
    if response.status_code >= 400:
        raise ValidationError("OAuth token request failed.")

    body = response.json()
    token = str(body.get("access_token") or "")
    if not token:
        raise ValidationError("OAuth token request failed.")

    expires = now + float(body.get("expires_in") or 300)
    _token_cache[str(source.id)] = (token, expires)

    return token


def _json_body(response: httpx.Response) -> dict[str, Any]:
    if not response.content:
        return {}

    try:
        loaded = response.json()
    except ValueError:
        return {"error": "invalid_response"}

    if isinstance(loaded, dict):
        return loaded

    return {"result": loaded}


def _unsafe_parameter(value: Any) -> bool:
    """Whether any value is a web address.

    A model could be talked into passing one, and the customer's system might then
    fetch it.
    """

    if isinstance(value, dict):
        return any(_unsafe_parameter(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_unsafe_parameter(item) for item in value)
    if not isinstance(value, str):
        return False

    text = value.strip()
    parsed = urlparse(text)

    return bool(parsed.scheme and parsed.netloc) or text.startswith("//")
