"""Register, test, propose, accept, and rediscover tenant sources."""

from typing import Any

from django.utils import timezone

from apps.common.db import atomic_core
from apps.common.exceptions import NotFoundError, PermissionDeniedError, ValidationError
from apps.integrations.models import IntegrationSource, ToolDefinition
from apps.integrations.services.security.egress import (
    assert_egress_allowed,
    assert_same_host,
)
from apps.integrations.services.security.vault import delete_secret, store_secret
from apps.integrations.services.sources.discovery import (
    discover_mcp,
    discover_openapi,
    sync_catalog,
)
from apps.integrations.services.telemetry import (
    ProductEvent,
    capture_product,
    emit,
    log_source_failure,
)
from apps.integrations.services.tools.transports import (
    fetch_document,
    list_mcp_tools,
    parse_document,
    probe_health,
)
from apps.organisations.models import Organisation


async def register_openapi(
    *,
    organisation_id,
    name: str,
    base_url: str,
    spec: dict[str, Any] | None = None,
    spec_url: str = "",
    auth_type: str = IntegrationSource.AuthType.NONE,
    secret: dict[str, Any] | None = None,
) -> IntegrationSource:
    organisation = await _organisation(organisation_id)
    await assert_egress_allowed(base_url)

    if spec_url:
        await assert_same_host(base_url, spec_url)

    if spec:
        parse_document(_dump(spec))
    elif not spec_url:
        raise ValidationError("An OpenAPI document or spec URL is required.")

    payload = await _checked_secret(auth_type, secret)
    return await _create_source(
        organisation=organisation,
        name=name,
        source_type=IntegrationSource.SourceType.OPENAPI,
        base_url=base_url,
        spec=spec or {},
        spec_url=spec_url,
        auth_type=auth_type,
        payload=payload,
    )


async def register_mcp(
    *,
    organisation_id,
    name: str,
    mcp_server_url: str,
    auth_type: str = IntegrationSource.AuthType.NONE,
    secret: dict[str, Any] | None = None,
) -> IntegrationSource:
    organisation = await _organisation(organisation_id)
    await assert_egress_allowed(mcp_server_url)
    payload = await _checked_secret(auth_type, secret)

    return await _create_source(
        organisation=organisation,
        name=name,
        source_type=IntegrationSource.SourceType.MCP,
        mcp_server_url=mcp_server_url,
        auth_type=auth_type,
        payload=payload,
    )


async def test_source(*, organisation_id, source_id) -> IntegrationSource:
    source = await _source(organisation_id, source_id)
    spec = None
    error_class = ""

    try:
        if source.source_type == IntegrationSource.SourceType.OPENAPI:
            spec = await _test_openapi(source)
        else:
            spec = {"mcp_tools": await list_mcp_tools(source)}
    except Exception as exc:
        error_class = type(exc).__name__

    source, product = await _record_test(
        organisation_id=organisation_id,
        source_id=source_id,
        spec=spec,
        error_class=error_class,
    )

    await capture_product(product)

    return source


@atomic_core
def _record_test(*, organisation_id, source_id, spec, error_class: str):
    source = _locked_source(organisation_id, source_id)
    source.last_checked_at = timezone.now()

    if error_class:
        source.status = IntegrationSource.Status.ERROR
        source.last_error_class = error_class
        source.tools.filter(status=ToolDefinition.Status.ENABLED).update(
            status=ToolDefinition.Status.DISABLED
        )
        log_source_failure(source_id=source.id, error_class=error_class)
        source.save()

        return source, None

    if spec is not None:
        source.spec = spec

    source.status = IntegrationSource.Status.CONNECTED
    source.last_error_class = ""
    source.save()

    product = emit(
        organisation=source.organisation,
        aggregate_type="integration_source",
        aggregate_id=source.id,
        event_type="integration_source.connected",
        payload={
            "source_id": str(source.id),
            "source_type": source.source_type,
            "name": source.name,
        },
        product_event="integration_source_connected",
    )

    return source, product


async def propose_source(*, organisation_id, source_id) -> list[ToolDefinition]:
    tools, product = await _propose(
        organisation_id=organisation_id, source_id=source_id
    )
    await capture_product(product)
    return tools


@atomic_core
def _propose(*, organisation_id, source_id):
    source = _locked_source(organisation_id, source_id)
    if source.status != IntegrationSource.Status.CONNECTED:
        raise ValidationError("Test the connection before proposing tools.")

    return _sync_and_announce(source, _catalog(source))


async def rediscover_source(*, organisation_id, source_id) -> list[ToolDefinition]:
    source = await _source(organisation_id, source_id)
    if source.status != IntegrationSource.Status.CONNECTED:
        raise ValidationError("Test the connection before rediscovering tools.")

    spec = None

    if source.source_type == IntegrationSource.SourceType.MCP:
        spec = {"mcp_tools": await list_mcp_tools(source)}
    elif source.spec_url:
        spec = await fetch_document(source, source.spec_url)

    tools, product = await _rediscover(
        organisation_id=organisation_id, source_id=source_id, spec=spec
    )
    await capture_product(product)

    return tools


@atomic_core
def _rediscover(*, organisation_id, source_id, spec):
    source = _locked_source(organisation_id, source_id)
    if source.status != IntegrationSource.Status.CONNECTED:
        raise ValidationError("Test the connection before rediscovering tools.")

    if spec is not None:
        source.spec = spec
        source.save(update_fields=["spec", "updated_at"])

    return _sync_and_announce(source, _catalog(source))


@atomic_core
def accept_tool(*, organisation_id, source_id, tool_id) -> ToolDefinition:
    tool = _tool(organisation_id, source_id, tool_id)
    if tool.status != ToolDefinition.Status.PROPOSED:
        raise PermissionDeniedError("Only a proposed tool can be accepted.")

    if tool.action_tier == ToolDefinition.ActionTier.READ:
        pass
    elif tool.action_tier == ToolDefinition.ActionTier.WRITE:
        pass
    elif tool.action_tier == ToolDefinition.ActionTier.HIGH_RISK:
        _require_hra_link(organisation_id, tool.hra_code)
    else:
        raise PermissionDeniedError("This tool tier cannot be accepted.")

    tool.status = ToolDefinition.Status.ENABLED
    tool.save(update_fields=["status", "updated_at"])

    emit(
        organisation=tool.organisation,
        aggregate_type="tool_definition",
        aggregate_id=tool.id,
        event_type="tool.enabled",
        payload={
            "tool_id": str(tool.id),
            "source_id": str(tool.source_id),
            "name": tool.name,
            "action_tier": tool.action_tier,
            "hra_code": tool.hra_code,
        },
        product_event=None,
    )

    return tool


@atomic_core
def update_tool(
    *,
    organisation_id,
    source_id,
    tool_id,
    hra_code: str | None = None,
    action_tier: str | None = None,
    requires_idv: bool | None = None,
    display_name: str | None = None,
    summary: str | None = None,
) -> ToolDefinition:
    """Link a high-risk code, reword the tool, or classify it by hand.

    A hand-set tier or identity flag locks the classification, so later
    rediscovery keeps it instead of re-guessing from names and paths.
    """

    tool = _tool(organisation_id, source_id, tool_id)
    fields: list[str] = []

    if hra_code is not None:
        cleaned = (hra_code or "").strip()
        if cleaned:
            _require_hra_link(organisation_id, cleaned)

        tool.hra_code = cleaned
        fields.append("hra_code")

    if action_tier is not None:
        if action_tier not in ToolDefinition.ActionTier.values:
            raise ValidationError("action_tier must be read, write or high_risk.")

        tool.action_tier = action_tier
        fields.append("action_tier")

    if requires_idv is not None:
        tool.requires_idv = requires_idv
        fields.append("requires_idv")

    if action_tier is not None or requires_idv is not None:
        tool.classification_locked = True
        fields.append("classification_locked")

    if display_name is not None:
        tool.display_name = display_name.strip()
        fields.append("display_name")

    if summary is not None:
        tool.summary = summary.strip()
        fields.append("summary")

    if (
        tool.action_tier == ToolDefinition.ActionTier.HIGH_RISK
        and tool.status == ToolDefinition.Status.ENABLED
    ):
        # An enabled high-risk tool must always route through an approval.
        _require_hra_link(organisation_id, tool.hra_code)

    if not fields:
        return tool

    fields.append("updated_at")
    tool.save(update_fields=fields)

    return tool


def _require_hra_link(organisation_id, code: str) -> None:
    from apps.actions.models import HighRiskActionDefinition

    cleaned = (code or "").strip()
    if not cleaned:
        raise ValidationError("Link a high-risk action code before enabling this tool.")

    exists = HighRiskActionDefinition.objects.filter(
        organisation_id=organisation_id,
        code=cleaned,
        is_active=True,
    ).exists()
    if not exists:
        raise ValidationError(
            f"No active high-risk action definition found for code '{cleaned}'."
        )


async def disable_tool(*, organisation_id, source_id, tool_id) -> ToolDefinition:
    tool = (
        await ToolDefinition.objects.select_related("organisation", "source")
        .filter(
            pk=tool_id,
            source_id=source_id,
            organisation_id=organisation_id,
        )
        .afirst()
    )
    if tool is None:
        raise NotFoundError("Tool not found.")

    tool.status = ToolDefinition.Status.DISABLED
    await tool.asave(update_fields=["status", "updated_at"])

    return tool


@atomic_core
def rotate_credentials(
    *,
    organisation_id,
    source_id,
    auth_type: str,
    secret: dict[str, Any] | None,
) -> IntegrationSource:
    source = _locked_source(organisation_id, source_id)

    if auth_type not in IntegrationSource.AuthType.values:
        raise ValidationError("Unsupported auth type.")

    payload = _secret_payload(auth_type, secret)
    old_ref = source.vault_secret_ref
    source.auth_type = auth_type

    if payload is None:
        source.vault_secret_ref = ""
    else:
        source.vault_secret_ref = store_secret(
            organisation=source.organisation, payload=payload
        )

    source.status = IntegrationSource.Status.DRAFT
    source.last_error_class = ""
    source.save(
        update_fields=[
            "auth_type",
            "vault_secret_ref",
            "status",
            "last_error_class",
            "updated_at",
        ]
    )

    if old_ref and old_ref != source.vault_secret_ref:
        delete_secret(organisation_id=organisation_id, ref=old_ref)

    return source


@atomic_core
def delete_source(*, organisation_id, source_id, force: bool = False) -> None:
    source = _locked_source(organisation_id, source_id)
    enabled = source.tools.filter(status=ToolDefinition.Status.ENABLED)
    if enabled.exists() and not force:
        raise ValidationError(
            "Disable or force-delete this source before removing enabled tools."
        )

    if force:
        enabled.update(status=ToolDefinition.Status.DISABLED)

    vault_ref = source.vault_secret_ref
    source.tools.all().delete()
    source.delete()

    if vault_ref:
        delete_secret(organisation_id=organisation_id, ref=vault_ref)


@atomic_core
def _create_source(
    *,
    organisation: Organisation,
    name: str,
    source_type: str,
    auth_type: str,
    payload: dict[str, Any] | None,
    base_url: str = "",
    mcp_server_url: str = "",
    spec: dict[str, Any] | None = None,
    spec_url: str = "",
) -> IntegrationSource:
    source = IntegrationSource(
        organisation=organisation,
        name=name.strip(),
        source_type=source_type,
        base_url=base_url,
        mcp_server_url=mcp_server_url,
        spec=spec or {},
        spec_url=spec_url,
        auth_type=auth_type,
        status=IntegrationSource.Status.DRAFT,
    )

    if payload is not None:
        source.vault_secret_ref = store_secret(
            organisation=organisation, payload=payload
        )

    source.save()
    return source


async def _checked_secret(
    auth_type: str, secret: dict[str, Any] | None
) -> dict[str, Any] | None:
    if auth_type not in IntegrationSource.AuthType.values:
        raise ValidationError("Unsupported auth type.")

    payload = _secret_payload(auth_type, secret)
    if payload and payload.get("token_url"):
        await assert_egress_allowed(payload["token_url"])

    return payload


def _secret_payload(
    auth_type: str, secret: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Check the credentials for this kind of sign-in and shape them for the vault."""

    if auth_type == IntegrationSource.AuthType.NONE:
        return None

    secret = secret or {}

    if auth_type == IntegrationSource.AuthType.API_KEY:
        value = str(secret.get("value") or "")
        if not value:
            raise ValidationError("API key is required.")

        return {
            "header": str(secret.get("header") or "X-Api-Key"),
            "value": value,
        }

    if auth_type == IntegrationSource.AuthType.BEARER:
        token = str(secret.get("token") or "")
        if not token:
            raise ValidationError("Bearer token is required.")

        return {"token": token}

    token_url = str(secret.get("token_url") or "")
    client_id = str(secret.get("client_id") or "")
    client_secret = str(secret.get("client_secret") or "")
    if not token_url or not client_id or not client_secret:
        raise ValidationError("OAuth client credentials are required.")

    return {
        "token_url": token_url,
        "client_id": client_id,
        "client_secret": client_secret,
    }


async def _test_openapi(source: IntegrationSource) -> dict[str, Any] | None:
    await assert_egress_allowed(source.base_url)
    spec = None

    if source.spec_url:
        spec = await fetch_document(source, source.spec_url)
    elif source.spec:
        parse_document(_dump(source.spec))
    else:
        raise ValidationError("OpenAPI spec is required.")

    health = await probe_health(source)
    if health.status_code in {401, 403}:
        raise PermissionDeniedError("Integration authentication failed.")
    if health.status_code >= 500:
        raise ValidationError("Integration is unreachable.")

    return spec


def _catalog(source: IntegrationSource):
    if source.source_type == IntegrationSource.SourceType.MCP:
        tools = (source.spec or {}).get("mcp_tools") or []
        return discover_mcp(tools)
    return discover_openapi(source.spec or {})


def _sync_and_announce(
    source, discovered
) -> tuple[list[ToolDefinition], ProductEvent | None]:
    before = set(source.tools.values_list("id", flat=True))
    saved = sync_catalog(source, discovered)
    announced = [
        tool
        for tool in saved
        if tool.id not in before and tool.status == ToolDefinition.Status.PROPOSED
    ]

    product = None

    if announced:
        product = emit(
            organisation=source.organisation,
            aggregate_type="integration_source",
            aggregate_id=source.id,
            event_type="tool.proposed",
            payload={
                "source_id": str(source.id),
                "tool_names": [tool.name for tool in announced],
            },
            product_event="tools_proposed",
        )

    return saved, product


async def _organisation(organisation_id) -> Organisation:
    organisation = await Organisation.objects.filter(pk=organisation_id).afirst()
    if organisation is None:
        raise NotFoundError("Organisation not found.")

    return organisation


async def _source(organisation_id, source_id) -> IntegrationSource:
    source = await (
        IntegrationSource.objects.select_related("organisation")
        .filter(pk=source_id, organisation_id=organisation_id)
        .afirst()
    )
    if source is None:
        raise NotFoundError("Integration source not found.")

    return source


def _locked_source(organisation_id, source_id) -> IntegrationSource:
    source = (
        IntegrationSource.objects.select_for_update()
        .select_related("organisation")
        .filter(pk=source_id, organisation_id=organisation_id)
        .first()
    )
    if source is None:
        raise NotFoundError("Integration source not found.")

    return source


def _tool(organisation_id, source_id, tool_id) -> ToolDefinition:
    tool = (
        ToolDefinition.objects.select_related("organisation", "source")
        .filter(
            pk=tool_id,
            source_id=source_id,
            organisation_id=organisation_id,
        )
        .first()
    )
    if tool is None:
        raise NotFoundError("Tool not found.")

    return tool


def _dump(spec: dict[str, Any]) -> str:
    import json

    return json.dumps(spec)
