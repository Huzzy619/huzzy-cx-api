"""Voicebot tool execution boundary.

The model never touches the database or external APIs directly. Every tool
call passes through here, where the platform enforces tool allow-lists,
customer-verification gates, tenant scope and idempotency, and records an
invocation and audit trail.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass

from django.utils import timezone

from apps.audit.models import record_audit_event
from apps.common.db import atomic_core
from apps.common.exceptions import KoraError, ValidationError
from apps.integrations.services import get_support_case
from apps.routing.services import request_human_handoff
from apps.voice_agents.models import VoiceSession, VoiceToolInvocation
from apps.voice_agents.providers import (
    get_knowledge_provider,
    get_transaction_provider,
)
from apps.voice_agents.schemas import (
    VERIFICATION_REQUIRED_TOOLS,
    VoiceAgentConfig,
)
from apps.voice_agents.services.sessions import (
    allowed_tools_for_session,
    end_voice_session,
    verify_caller_identity,
)


@dataclass(frozen=True)
class VoiceToolResult:
    status: str
    output: dict
    invocation_id: uuid.UUID


def _digest(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


async def execute_voice_tool(
    *,
    session: VoiceSession,
    tool_name: str,
    idempotency_key: str,
    payload: dict,
) -> VoiceToolResult:
    session = await VoiceSession.objects.select_related(
        "organisation", "interaction", "voice_agent_version", "verified_customer"
    ).aget(pk=session.pk)
    allowed = allowed_tools_for_session(session)
    if tool_name not in allowed:
        invocation = await _record_invocation(
            session=session,
            tool_name=tool_name,
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if invocation.status == VoiceToolInvocation.Status.REQUESTED:
            await _finish(
                invocation,
                status=VoiceToolInvocation.Status.DENIED,
                error_code="tool_not_enabled",
            )
        return VoiceToolResult(
            status="denied",
            output={"error": "tool_not_enabled"},
            invocation_id=invocation.id,
        )

    if tool_name in VERIFICATION_REQUIRED_TOOLS and not session.is_verified():
        invocation = await _record_invocation(
            session=session,
            tool_name=tool_name,
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if invocation.status == VoiceToolInvocation.Status.REQUESTED:
            await _finish(
                invocation,
                status=VoiceToolInvocation.Status.DENIED,
                error_code="identity_not_verified",
            )
        return VoiceToolResult(
            status="denied",
            output={"error": "identity_not_verified"},
            invocation_id=invocation.id,
        )

    invocation = await _record_invocation(
        session=session,
        tool_name=tool_name,
        idempotency_key=idempotency_key,
        payload=payload,
    )
    if invocation.status == VoiceToolInvocation.Status.SUCCEEDED:
        # Idempotent replay: return the stored result instead of re-executing.
        return VoiceToolResult(
            status="succeeded",
            output=invocation.result,
            invocation_id=invocation.id,
        )
    if invocation.status in {
        VoiceToolInvocation.Status.DENIED,
        VoiceToolInvocation.Status.FAILED,
    }:
        return VoiceToolResult(
            status=invocation.status,
            output=invocation.result or {"error": invocation.error_code},
            invocation_id=invocation.id,
        )

    config = session.voice_agent_version.config or {}
    handler = _HANDLERS.get(tool_name)
    if handler is None and tool_name in (config.get("integration_tools") or []):
        handler = _handle_integration_tool
    if handler is None:
        await _finish(
            invocation,
            status=VoiceToolInvocation.Status.FAILED,
            error_code="unknown_tool",
            result={"error": "unknown_tool"},
        )
        return VoiceToolResult(
            status="failed",
            output={"error": "unknown_tool"},
            invocation_id=invocation.id,
        )
    try:
        if handler is _handle_integration_tool:
            output = await handler(
                session=session, payload=payload, tool_name=tool_name
            )
        else:
            output = await handler(session=session, payload=payload)
    except KoraError as exc:
        await _finish(
            invocation,
            status=VoiceToolInvocation.Status.FAILED,
            error_code=exc.code,
            result={"error": exc.code},
        )
        return VoiceToolResult(
            status="failed",
            output={"error": exc.code},
            invocation_id=invocation.id,
        )

    await _succeed(invocation, tool_name=tool_name, result=output)
    return VoiceToolResult(
        status="succeeded", output=output, invocation_id=invocation.id
    )


@atomic_core
def _record_invocation(
    *,
    session: VoiceSession,
    tool_name: str,
    idempotency_key: str,
    payload: dict,
) -> VoiceToolInvocation:
    existing = VoiceToolInvocation.objects.filter(
        organisation=session.organisation,
        idempotency_key=idempotency_key,
    ).first()
    if existing is not None:
        return existing

    return VoiceToolInvocation.objects.create(
        organisation=session.organisation,
        voice_session=session,
        interaction=session.interaction,
        tool_name=tool_name,
        idempotency_key=idempotency_key,
        status=VoiceToolInvocation.Status.REQUESTED,
        input_digest=_digest(payload),
    )


@atomic_core
def _succeed(invocation: VoiceToolInvocation, *, tool_name: str, result: dict) -> None:
    _finish.sync(invocation, status=VoiceToolInvocation.Status.SUCCEEDED, result=result)
    record_audit_event(
        organisation=invocation.organisation,
        actor_type="ai",
        action="voice_tool.executed",
        resource_type="voice_tool_invocation",
        resource_id=str(invocation.id),
        metadata={"tool_name": tool_name},
    )


@atomic_core
def _finish(
    invocation: VoiceToolInvocation,
    *,
    status: str,
    result: dict | None = None,
    error_code: str = "",
) -> None:
    invocation.status = status
    invocation.result = result or {}
    invocation.error_code = error_code
    invocation.completed_at = timezone.now()
    invocation.save(
        update_fields=[
            "status",
            "result",
            "error_code",
            "completed_at",
            "updated_at",
        ]
    )


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


async def _handle_knowledge(*, session: VoiceSession, payload: dict) -> dict:
    query = str(payload.get("query", ""))
    provider = get_knowledge_provider()
    config = session.voice_agent_version.config or {}
    source_ids = config.get("knowledge_source_ids") or []
    kwargs = {"organisation": session.organisation, "query": query, "limit": 3}
    # Providers that accept source scoping will use it; others ignore via Protocol.
    try:
        matches = await provider.search(**kwargs, source_ids=source_ids)  # type: ignore[call-arg]
    except TypeError:
        matches = await provider.search(**kwargs)
    if source_ids:
        allowed = {str(sid) for sid in source_ids}
        matches = [
            m
            for m in matches
            if getattr(m, "source_id", None) is None
            or str(m.source_id) in allowed
            or str(m.document_id) in allowed
        ]
    return {
        "query": query,
        "matches": [
            {
                "document_id": match.document_id,
                "title": match.title,
                "snippet": match.snippet,
            }
            for match in matches
        ],
    }


async def _handle_integration_tool(
    *, session: VoiceSession, payload: dict, tool_name: str
) -> dict:
    from apps.integrations.services.execute import execute_tool

    parameters = {k: v for k, v in payload.items() if not str(k).startswith("_")}
    key = str(payload.get("idempotency_key") or "").strip() or (
        f"voice-int:{session.id}:{tool_name}:{uuid.uuid4().hex[:12]}"
    )
    result = await execute_tool(
        organisation_id=session.organisation_id,
        interaction_id=session.interaction_id,
        tool_name=tool_name,
        parameters=parameters,
        idempotency_key=key,
    )
    return {
        "status": result.status,
        "result": result.structured_result,
        "speech_hint": result.speech_hint,
    }


async def _handle_transfer_subagent(*, session: VoiceSession, payload: dict) -> dict:
    """Swap instructions to a named sub-agent (same session)."""

    name = str(payload.get("name") or "").strip()
    config = VoiceAgentConfig.model_validate(session.voice_agent_version.config)
    match = next((s for s in config.sub_agents if s.name == name), None)
    if match is None:
        raise ValidationError(f"Unknown sub-agent: {name}")
    return {
        "status": "transferred",
        "sub_agent": match.name,
        "system_prompt": match.system_prompt,
        "tools": list(match.tools),
        "knowledge_source_ids": [str(x) for x in match.knowledge_source_ids],
        "message": f"Now handling as sub-agent '{match.name}'.",
    }


async def _handle_verify_identity(*, session: VoiceSession, payload: dict) -> dict:
    result = await verify_caller_identity(
        session=session,
        factor=str(payload.get("factor", "")),
        method=str(payload.get("method", "factor")),
    )
    messages = {
        "verified": "Identity verified.",
        "failed": "I couldn't verify those details.",
        "locked_out": ("I can't verify that here. Let me pass you to a colleague."),
    }
    return {
        "status": result.status,
        "attempts_remaining": result.attempts_remaining,
        "message": messages.get(result.status, ""),
    }


async def _handle_transaction_status(*, session: VoiceSession, payload: dict) -> dict:
    reference = str(payload.get("transaction_reference", ""))
    if not reference:
        raise ValidationError("transaction_reference is required.")
    provider = get_transaction_provider()
    result = await provider.get_status(
        organisation=session.organisation,
        customer=session.verified_customer,
        reference=reference,
    )
    return {
        "transaction_reference": result.reference,
        "status": result.status,
        "amount_display": result.amount_display,
        "currency": result.currency,
        "customer_message": result.customer_message,
    }


async def _handle_get_support_case(*, session: VoiceSession, payload: dict) -> dict:
    reference = str(payload.get("reference", ""))
    case = await get_support_case(
        organisation=session.organisation,
        customer=session.verified_customer,
        reference=reference,
    )
    if case is None:
        return {"found": False}
    return {
        "found": True,
        "reference": case.reference,
        "subject": case.subject,
        "status": case.status,
    }


async def _handle_handoff(*, session: VoiceSession, payload: dict) -> dict:
    config = VoiceAgentConfig.model_validate(session.voice_agent_version.config)
    outcome = await request_human_handoff(
        interaction=session.interaction,
        queue_id=payload.get("queue_id"),
        default_queue_id=config.default_queue_id,
        reason=str(payload.get("reason", "")),
    )
    return {
        "status": outcome.status,
        "queue_id": str(outcome.queue_id) if outcome.queue_id else None,
        "fallback_message": outcome.fallback_message,
        "assignment_id": (
            str(outcome.assignment_id) if outcome.assignment_id else None
        ),
        "reserved_agent_id": (
            str(outcome.reserved_agent_id) if outcome.reserved_agent_id else None
        ),
    }


async def _handle_end_interaction(*, session: VoiceSession, payload: dict) -> dict:
    await end_voice_session(
        session=session, reason=str(payload.get("reason", "voicebot_ended"))
    )
    return {"status": "ended"}


_HANDLERS = {
    "search_approved_knowledge": _handle_knowledge,
    "verify_caller_identity": _handle_verify_identity,
    "get_transaction_status": _handle_transaction_status,
    "get_support_case": _handle_get_support_case,
    "request_human_handoff": _handle_handoff,
    "end_interaction": _handle_end_interaction,
    "transfer_to_subagent": _handle_transfer_subagent,
}
