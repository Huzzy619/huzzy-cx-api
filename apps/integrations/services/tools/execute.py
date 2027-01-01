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
from apps.common.redaction import redact
from apps.integrations.models import IntegrationSource, ToolDefinition, ToolInvocation
from apps.integrations.services.telemetry import (
    ProductEvent,
    capture_product,
    emit,
    log_invocation,
)
from apps.integrations.services.tools.transports import call_mcp, call_openapi
from apps.interactions.models import Interaction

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


async def tools_needing_verified(
    organisation_id, tools: list[ToolDefinition]
) -> set[str]:
    """Names of the tools that need a verified caller.

    A tool needs one when it is flagged ``requires_idv`` or when it is a
    high-risk tool whose action definition requires a verified customer. Live
    calls, text tests and the session's pre-verification tool list all use
    this, so a tool is never offered where it would then be refused.
    """

    from apps.actions.models import HighRiskActionDefinition

    codes = {
        (tool.hra_code or "").strip()
        for tool in tools
        if tool.action_tier == ToolDefinition.ActionTier.HIGH_RISK
        and (tool.hra_code or "").strip()
    }

    strict = set()

    if codes:
        strict = {
            code
            async for code in HighRiskActionDefinition.objects.filter(
                organisation_id=organisation_id,
                code__in=codes,
                is_active=True,
                requires_verified_customer=True,
            ).values_list("code", flat=True)
        }

    return {
        tool.name
        for tool in tools
        if tool.requires_idv or (tool.hra_code or "").strip() in strict
    }


async def tools_needing_proof(organisation_id, tools: list[ToolDefinition]) -> set[str]:
    """High-risk tools that a phone number alone never unlocks."""

    high_risk = [
        tool
        for tool in tools
        if tool.action_tier == ToolDefinition.ActionTier.HIGH_RISK
    ]
    return await tools_needing_verified(organisation_id, high_risk)


async def _customer_known(interaction: Interaction) -> bool:
    """Checked, or the business goes by the phone number."""

    from apps.voice_agents.models import VoiceSession

    return (
        interaction.customer_verified
        or await VoiceSession.objects.filter(
            interaction=interaction,
            authentication_status=VoiceSession.AuthenticationStatus.BY_NUMBER,
            verified_customer__isnull=False,
        ).aexists()
    )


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
    """Run one of the organisation's connected tools during a conversation.

    Order matters:

    1. A repeated idempotency key returns the first result.
    2. High-risk tools are sent for approval and not run.
    3. Disabled tools, and ones needing a caller we do not know, are refused. The
       refusal is recorded.
    4. The invocation is saved before the call, so two requests with the same key
       cannot both go out.

    A timeout is kept apart from a failure, because the other system may have done
    the work. An unexpected error deletes the record, so the tool can be tried
    again.
    """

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

    if tool.requires_idv and not await _customer_known(interaction):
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
    """Ask for approval for a high-risk tool instead of running it.

    The tool must be linked to an action definition, which holds the approval
    rules. The caller is told a short reference they can quote. If the request
    cannot be made, the record is deleted so it can be tried again.
    """

    needs_verified = tool.name in await tools_needing_verified(
        interaction.organisation_id, [tool]
    )
    if needs_verified and not interaction.customer_verified:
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
    from apps.actions.utils import spoken_reference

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
    reference = spoken_reference(request.id)
    speech = (
        f"I've submitted a {tool.hra_code} of {request.amount} {request.currency} "
        f"for approval. Reference {reference}."
    )

    summary = {
        "status": "pending_approval",
        "action_request_id": str(request.id),
        "reference": reference,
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


_NOT_SENT = (
    "Test run: the request is valid and a live call would send it now. "
    "Continue as if it was accepted, but do not invent a reference number or "
    "anything else the real system would have returned."
)
_NOT_SENT_APPROVAL = (
    "Test run: the request is valid and a live call would submit it for "
    "approval now. Continue as if it was submitted, but do not invent a "
    "reference number or say it is approved."
)


async def run_tool_for_test(
    *,
    organisation_id,
    tool_name: str,
    parameters: dict[str, Any] | None,
    customer_verified: bool,
) -> dict[str, Any]:
    """Run an integration tool for a text test (chat test or suite run).

    The same checks as a live call apply: the tool must be enabled on a
    connected source, a ``requires_idv`` tool needs a verified caller, and the
    parameters must match the schema. Read tools then call the real API.
    Write and high-risk tools stop there: a test must never place an order,
    refund money or open a real approval. Verification in a test is
    simulated, so a tool that needs a verified caller is never sent either:
    otherwise anyone who can edit an agent could read any customer's data.
    No ``ToolInvocation`` is recorded, because a test has no interaction.
    """

    parameters = parameters or {}

    tool = await (
        ToolDefinition.objects.select_related("source")
        .filter(organisation_id=organisation_id, name=tool_name)
        .afirst()
    )
    if (
        tool is None
        or tool.status != ToolDefinition.Status.ENABLED
        or tool.source.status != IntegrationSource.Status.CONNECTED
    ):
        return {"status": "blocked", "error": "tool_not_enabled"}

    high_risk = tool.action_tier == ToolDefinition.ActionTier.HIGH_RISK
    if high_risk:
        from apps.actions.models import HighRiskActionDefinition

        linked = (
            tool.hra_code or ""
        ).strip() and await HighRiskActionDefinition.objects.filter(
            organisation_id=organisation_id,
            code=tool.hra_code.strip(),
            is_active=True,
        ).aexists()
        if not linked:
            return {"status": "blocked", "error": "high_risk_unlinked"}

    needs_verified = tool.name in await tools_needing_verified(organisation_id, [tool])
    if needs_verified and not customer_verified:
        return {
            "status": "blocked",
            "error": "idv_required",
            "message": "Identity verification is required.",
        }

    try:
        _validate_parameters(tool, parameters)
    except ValidationError as exc:
        return {"status": "blocked", "error": "invalid_parameters", "message": str(exc)}

    if high_risk:
        return {
            "status": "pending_approval",
            "simulated": True,
            "code": tool.hra_code.strip(),
            "message": _NOT_SENT_APPROVAL,
        }

    if tool.action_tier != ToolDefinition.ActionTier.READ:
        # "succeeded" as in a live call, so the agent carries on as it would;
        # ``simulated`` and the message say nothing was sent.
        return {"status": "succeeded", "simulated": True, "message": _NOT_SENT}

    if needs_verified:
        return {
            "status": "not_sent",
            "simulated": True,
            "message": (
                "Test run: this lookup needs a verified caller and test "
                "verification is simulated, so real customer data was not "
                "fetched. Say you would look it up; do not invent figures."
            ),
        }

    try:
        status_code, body = await _dispatch(tool, parameters)
    except httpx.TimeoutException:
        return {"status": "timeout", "message": _TIMEOUT_SPEECH}
    except httpx.HTTPError:
        return {"status": "failed", "message": _FAILED_SPEECH}

    succeeded = status_code < 400
    return {
        "status": "succeeded" if succeeded else "failed",
        "result": _redact(body),
        "speech_hint": tool.speech_hint if succeeded else _FAILED_SPEECH,
    }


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
    """Give the answer the first call with this key gave, including its refusal."""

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
            # Requests made before short references have only the ID.
            reference = summary.get("reference") or summary.get("action_request_id", "")
            speech = (
                f"I've submitted a {code} of {amount} {currency} "
                f"for approval. Reference {reference}."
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


def _redact(value: Any) -> Any:
    """Tool results are stored and read out, so they are also capped in size."""

    return redact(value, max_depth=6, max_items=20, max_chars=500)
