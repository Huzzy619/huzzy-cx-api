"""Tool proxy. Workers call this instead of a tenant API or MCP server."""

import hashlib
import json
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

import httpx
from django.db import IntegrityError
from jsonschema import Draft202012Validator

from apps.common.db import atomic_core
from apps.common.exceptions import (
    IdvRequiredError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from apps.integrations.models import IntegrationSource, ToolDefinition, ToolInvocation
from apps.integrations.services.dispatch import call_mcp, call_openapi
from apps.integrations.services.telemetry import (
    ProductEvent,
    capture_product,
    emit,
    log_invocation,
)
from apps.interactions.models import Interaction

_SECRET_KEYS = frozenset(
    {
        "password",
        "secret",
        "token",
        "authorization",
        "api_key",
        "client_secret",
        "access_token",
    }
)
_TIMEOUT_SPEECH = "I couldn't reach that system in time."
_FAILED_SPEECH = "I couldn't complete that lookup."
_CALLABLE_TIERS = frozenset(
    {
        ToolDefinition.ActionTier.READ,
        ToolDefinition.ActionTier.WRITE,
    }
)


@dataclass(frozen=True)
class ExecuteResult:
    status: str
    structured_result: dict[str, Any]
    speech_hint: str
    invocation_id: UUID


async def execute_tool(
    *,
    organisation_id,
    interaction_id,
    tool_name: str,
    parameters: dict[str, Any] | None,
    idempotency_key: str,
    user_id=None,
    is_service: bool = True,
) -> ExecuteResult:
    parameters = parameters or {}
    interaction = await _interaction(organisation_id, interaction_id)
    existing = await _invocation(interaction.organisation_id, idempotency_key)
    if existing is not None:
        return _replay(existing)

    tool = await (
        ToolDefinition.objects.select_related("source")
        .filter(organisation_id=interaction.organisation_id, name=tool_name)
        .afirst()
    )
    blocked = {
        "interaction": interaction,
        "tool": tool,
        "tool_name": tool_name,
        "parameters": parameters,
        "idempotency_key": idempotency_key,
    }
    if (
        tool is not None
        and tool.status == ToolDefinition.Status.ENABLED
        and tool.action_tier == ToolDefinition.ActionTier.HIGH_RISK
        and tool.source.status == IntegrationSource.Status.CONNECTED
    ):
        return await _submit_high_risk(
            interaction=interaction,
            tool=tool,
            parameters=parameters,
            idempotency_key=idempotency_key,
            user_id=user_id,
            is_service=is_service,
        )

    if (
        tool is None
        or tool.status != ToolDefinition.Status.ENABLED
        or tool.action_tier not in _CALLABLE_TIERS
        or tool.source.status != IntegrationSource.Status.CONNECTED
    ):
        invocation = await _blocked(**blocked, error_code="tool_not_enabled")
        raise PermissionDeniedError(
            "Tool is not enabled.",
            invocation_id=str(invocation.id),
        )

    if tool.requires_idv and not interaction.customer_verified:
        await _blocked(**blocked, error_code="idv_required")
        raise IdvRequiredError(
            "Identity verification is required.",
            tool_name=tool.name,
        )

    _validate_parameters(tool, parameters)

    try:
        invocation = await _start_invocation(
            interaction=interaction,
            tool=tool,
            parameters=parameters,
            idempotency_key=idempotency_key,
        )
    except IntegrityError as exc:
        existing = await _invocation(interaction.organisation_id, idempotency_key)
        if existing is None:
            raise ValidationError("Tool invocation idempotency conflict.") from exc
        return _replay(existing)

    started = time.perf_counter()
    try:
        status_code, body = await _dispatch(tool, parameters)
    except httpx.TimeoutException:
        return await _settle_failure(
            interaction,
            tool,
            invocation,
            started,
            status=ToolInvocation.Status.TIMEOUT,
            error_code="tool_timeout",
            result_status="timeout",
            speech=_TIMEOUT_SPEECH,
        )
    except httpx.HTTPError:
        return await _settle_failure(
            interaction,
            tool,
            invocation,
            started,
            status=ToolInvocation.Status.FAILED,
            error_code="tool_failed",
            result_status="failed",
            speech=_FAILED_SPEECH,
        )
    except Exception:
        await invocation.adelete()
        raise

    latency_ms = _elapsed(started)
    summary = _redact(body)
    succeeded = status_code < 400
    final = ToolInvocation.Status.SUCCESS if succeeded else ToolInvocation.Status.FAILED
    product = await _complete(
        invocation,
        interaction=interaction,
        tool=tool,
        status=final,
        summary=summary,
        latency_ms=latency_ms,
        error_code="" if succeeded else "upstream_error",
        http_status_code=status_code,
    )
    await capture_product(product)
    _audit(interaction, tool, latency_ms, final)
    return ExecuteResult(
        status="succeeded" if succeeded else "failed",
        structured_result=summary,
        speech_hint=tool.speech_hint if succeeded else _FAILED_SPEECH,
        invocation_id=invocation.id,
    )


async def _submit_high_risk(
    *,
    interaction: Interaction,
    tool: ToolDefinition,
    parameters: dict[str, Any],
    idempotency_key: str,
    user_id,
    is_service: bool,
) -> ExecuteResult:
    if tool.requires_idv and not interaction.customer_verified:
        await _blocked(
            interaction=interaction,
            tool=tool,
            tool_name=tool.name,
            parameters=parameters,
            idempotency_key=idempotency_key,
            error_code="idv_required",
        )
        raise IdvRequiredError(
            "Identity verification is required.",
            tool_name=tool.name,
        )
    if not (tool.hra_code or "").strip():
        await _blocked(
            interaction=interaction,
            tool=tool,
            tool_name=tool.name,
            parameters=parameters,
            idempotency_key=idempotency_key,
            error_code="high_risk_unlinked",
        )
        raise ValidationError(
            "This high-risk tool is not linked to an action definition."
        )
    _validate_parameters(tool, parameters)
    amount = _amount_from_parameters(parameters)
    from apps.actions.models import ActionRequest
    from apps.actions.services.submit import submit_action

    try:
        invocation = await _start_invocation(
            interaction=interaction,
            tool=tool,
            parameters=parameters,
            idempotency_key=idempotency_key,
        )
    except IntegrityError as exc:
        existing = await _invocation(interaction.organisation_id, idempotency_key)
        if existing is None:
            raise ValidationError("Tool invocation idempotency conflict.") from exc
        return _replay(existing)

    started = time.perf_counter()
    initiated_by = (
        ActionRequest.Initiator.AI_AGENT if is_service else ActionRequest.Initiator.USER
    )
    try:
        request = await submit_action(
            organisation_id=interaction.organisation_id,
            interaction_id=interaction.id,
            code=tool.hra_code.strip(),
            amount=amount,
            payload=parameters,
            user_id=user_id,
            initiated_by=initiated_by,
            is_service=is_service,
        )
    except Exception:
        await invocation.adelete()
        raise

    roles = list((request.policy_snapshot or {}).get("roles") or [])
    speech = (
        f"I've submitted a {tool.hra_code} of {request.amount} {request.currency} "
        f"for approval. Reference {request.id}."
    )
    summary = {
        "status": "pending_approval",
        "action_request_id": str(request.id),
        "code": tool.hra_code,
        "amount": str(request.amount),
        "currency": request.currency,
        "required_roles": roles,
    }
    latency_ms = _elapsed(started)
    product = await _complete(
        invocation,
        interaction=interaction,
        tool=tool,
        status=ToolInvocation.Status.SUCCESS,
        summary=summary,
        latency_ms=latency_ms,
        error_code="",
        http_status_code=0,
    )
    await capture_product(product)
    _audit(interaction, tool, latency_ms, ToolInvocation.Status.SUCCESS)
    return ExecuteResult(
        status="pending_approval",
        structured_result=summary,
        speech_hint=speech,
        invocation_id=invocation.id,
    )


def _amount_from_parameters(parameters: dict[str, Any]) -> Decimal:
    for key in ("amount", "value", "refund_amount"):
        raw = parameters.get(key)
        if raw is None or raw == "":
            continue
        try:
            return Decimal(str(raw))
        except (InvalidOperation, TypeError) as exc:
            raise ValidationError("Amount must be a decimal number.") from exc
    raise ValidationError(
        "Amount is required for high-risk tools (pass amount, value, or refund_amount)."
    )


async def _settle_failure(
    interaction: Interaction,
    tool: ToolDefinition,
    invocation: ToolInvocation,
    started: float,
    *,
    status: str,
    error_code: str,
    result_status: str,
    speech: str,
) -> ExecuteResult:
    latency_ms = _elapsed(started)
    summary = {"error": error_code}
    await _afinish(
        invocation,
        status=status,
        summary=summary,
        latency_ms=latency_ms,
        error_code=error_code,
    )
    _audit(interaction, tool, latency_ms, status)
    return ExecuteResult(
        status=result_status,
        structured_result=summary,
        speech_hint=speech,
        invocation_id=invocation.id,
    )


async def _invocation(organisation_id, idempotency_key: str) -> ToolInvocation | None:
    return await (
        ToolInvocation.objects.select_related("tool")
        .filter(organisation_id=organisation_id, idempotency_key=idempotency_key)
        .afirst()
    )


async def _start_invocation(
    *,
    interaction: Interaction,
    tool: ToolDefinition,
    parameters: dict[str, Any],
    idempotency_key: str,
) -> ToolInvocation:
    return await ToolInvocation.objects.acreate(
        organisation_id=interaction.organisation_id,
        interaction=interaction,
        tool=tool,
        tool_name=tool.name,
        args_hash=_digest(parameters),
        result_summary={"pending": True},
        status=ToolInvocation.Status.FAILED,
        idempotency_key=idempotency_key,
        error_code="in_progress",
    )


@atomic_core
def _complete(
    invocation: ToolInvocation,
    *,
    interaction: Interaction,
    tool: ToolDefinition,
    status: str,
    summary: dict[str, Any],
    latency_ms: float,
    error_code: str,
    http_status_code: int,
) -> ProductEvent | None:
    _finish(
        invocation,
        status=status,
        summary=summary,
        latency_ms=latency_ms,
        error_code=error_code,
        http_status_code=http_status_code,
    )
    return emit(
        organisation=interaction.organisation,
        aggregate_type="tool_invocation",
        aggregate_id=invocation.id,
        event_type="tool_executed",
        payload={
            "invocation_id": str(invocation.id),
            "tool_id": str(tool.id),
            "tool_name": tool.name,
            "source_type": tool.source.source_type,
            "status": status,
        },
        product_event="tool_executed",
    )


async def _interaction(organisation_id, interaction_id) -> Interaction:
    query = Interaction.objects.select_related("organisation").filter(pk=interaction_id)
    if organisation_id is not None:
        query = query.filter(organisation_id=organisation_id)
    interaction = await query.afirst()
    if interaction is None:
        raise NotFoundError("Interaction not found.")
    return interaction


async def _dispatch(tool: ToolDefinition, parameters: dict[str, Any]):
    source = tool.source
    if source.source_type == IntegrationSource.SourceType.OPENAPI:
        return await call_openapi(source, tool, parameters)
    return await call_mcp(source, tool, parameters)


def _validate_parameters(tool: ToolDefinition, parameters: dict[str, Any]) -> None:
    schema = tool.input_schema or {"type": "object"}
    validator = Draft202012Validator(schema)
    if not validator.is_valid(parameters):
        raise ValidationError("Parameters do not match the tool schema.")


async def _blocked(
    *,
    interaction: Interaction,
    tool: ToolDefinition | None,
    tool_name: str,
    parameters: dict[str, Any],
    idempotency_key: str,
    error_code: str,
) -> ToolInvocation:
    try:
        return await ToolInvocation.objects.acreate(
            organisation_id=interaction.organisation_id,
            interaction=interaction,
            tool=tool,
            tool_name=tool_name,
            args_hash=_digest(parameters),
            result_summary={"error": error_code},
            status=ToolInvocation.Status.BLOCKED_SECURITY,
            idempotency_key=idempotency_key,
            error_code=error_code,
        )
    except IntegrityError:
        return await ToolInvocation.objects.aget(
            organisation_id=interaction.organisation_id,
            idempotency_key=idempotency_key,
        )


def _replay(invocation: ToolInvocation) -> ExecuteResult:
    if invocation.error_code == "idv_required":
        raise IdvRequiredError("Identity verification is required.")
    if invocation.error_code == "tool_not_enabled":
        raise PermissionDeniedError("Tool is not enabled.")
    if invocation.error_code == "in_progress":
        raise ValidationError("Tool execution is already in progress.")
    hint = ""
    if invocation.tool_id and invocation.tool is not None:
        hint = invocation.tool.speech_hint
    if invocation.status == ToolInvocation.Status.TIMEOUT:
        return ExecuteResult(
            status="timeout",
            structured_result=invocation.result_summary,
            speech_hint=_TIMEOUT_SPEECH,
            invocation_id=invocation.id,
        )
    if invocation.status == ToolInvocation.Status.SUCCESS:
        summary = invocation.result_summary or {}
        if summary.get("status") == "pending_approval":
            amount = summary.get("amount", "")
            currency = summary.get("currency", "")
            code = summary.get("code", "action")
            request_id = summary.get("action_request_id", "")
            speech = (
                f"I've submitted a {code} of {amount} {currency} "
                f"for approval. Reference {request_id}."
            )
            return ExecuteResult(
                status="pending_approval",
                structured_result=summary,
                speech_hint=speech,
                invocation_id=invocation.id,
            )
        return ExecuteResult(
            status="succeeded",
            structured_result=summary,
            speech_hint=hint,
            invocation_id=invocation.id,
        )
    return ExecuteResult(
        status="failed",
        structured_result=invocation.result_summary or {"error": invocation.error_code},
        speech_hint=_FAILED_SPEECH,
        invocation_id=invocation.id,
    )


def _finish(
    invocation: ToolInvocation,
    *,
    status: str,
    summary: dict[str, Any],
    latency_ms: float,
    error_code: str,
    http_status_code: int | None = None,
) -> None:
    """Sync helper for nesting inside ``_complete`` / other cores."""

    invocation.status = status
    invocation.result_summary = summary
    invocation.latency_ms = latency_ms
    invocation.error_code = error_code
    invocation.http_status_code = http_status_code
    invocation.save(
        update_fields=[
            "status",
            "result_summary",
            "latency_ms",
            "error_code",
            "http_status_code",
            "updated_at",
        ]
    )


async def _afinish(
    invocation: ToolInvocation,
    *,
    status: str,
    summary: dict[str, Any],
    latency_ms: float,
    error_code: str,
    http_status_code: int | None = None,
) -> None:
    invocation.status = status
    invocation.result_summary = summary
    invocation.latency_ms = latency_ms
    invocation.error_code = error_code
    invocation.http_status_code = http_status_code
    await invocation.asave(
        update_fields=[
            "status",
            "result_summary",
            "latency_ms",
            "error_code",
            "http_status_code",
            "updated_at",
        ]
    )


def _audit(interaction, tool: ToolDefinition, latency_ms: float, status: str) -> None:
    log_invocation(
        organisation_id=interaction.organisation_id,
        source_type=tool.source.source_type,
        tool_name=tool.name,
        customer_verified=interaction.customer_verified,
        latency_ms=latency_ms,
        status=status,
    )


def _digest(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


def _elapsed(started: float) -> float:
    return (time.perf_counter() - started) * 1000


def _redact(value: Any, depth: int = 0) -> Any:
    if depth > 6:
        return None
    if isinstance(value, dict):
        return {
            str(key): _redact(item, depth + 1)
            for key, item in value.items()
            if str(key).lower() not in _SECRET_KEYS
        }
    if isinstance(value, list):
        return [_redact(item, depth + 1) for item in value[:20]]
    if isinstance(value, str):
        return value[:500]
    return value
