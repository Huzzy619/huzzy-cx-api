"""Voicebot tool execution boundary.

The model never touches the database or external APIs directly. Every tool
call passes through here, where the platform enforces tool allow-lists,
customer-verification gates, tenant scope and idempotency, and records an
invocation and audit trail.
"""

import hashlib
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import cast

from django.utils import timezone

from apps.audit.models import record_audit_event
from apps.common.db import atomic_core
from apps.common.exceptions import KoraError, ValidationError
from apps.integrations.services import get_support_case
from apps.routing.services import request_human_handoff
from apps.voice_agents.models import VoiceSession, VoiceToolInvocation
from apps.voice_agents.providers import get_knowledge_provider
from apps.voice_agents.schemas import VERIFICATION_REQUIRED_TOOLS, VoiceAgentConfig
from apps.voice_agents.services.sessions import (
    allowed_tools_for_session,
    end_voice_session,
    verify_caller_identity,
)

logger = logging.getLogger(__name__)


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
            await _afinish(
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
            await _afinish(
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

    version = session.voice_agent_version
    if version is None:
        await _afinish(
            invocation,
            status=VoiceToolInvocation.Status.FAILED,
            error_code="missing_agent_version",
            result={"error": "missing_agent_version"},
        )
        return VoiceToolResult(
            status="failed",
            output={"error": "missing_agent_version"},
            invocation_id=invocation.id,
        )
    config = version.config or {}
    handler = _HANDLERS.get(tool_name)
    if handler is None and tool_name in (config.get("integration_tools") or []):
        handler = _handle_integration_tool
    if handler is None:
        await _afinish(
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
            output = await _handle_integration_tool(
                session=session, payload=payload, tool_name=tool_name
            )
        elif handler is not None:
            tool_handler = cast(Callable[..., Awaitable[dict]], handler)
            output = await tool_handler(session=session, payload=payload)
        else:
            raise ValidationError("Tool handler missing.")
    except KoraError as exc:
        await _afinish(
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


async def _record_invocation(
    *,
    session: VoiceSession,
    tool_name: str,
    idempotency_key: str,
    payload: dict,
) -> VoiceToolInvocation:
    existing = await VoiceToolInvocation.objects.filter(
        organisation=session.organisation,
        idempotency_key=idempotency_key,
    ).afirst()
    if existing is not None:
        return existing

    return await VoiceToolInvocation.objects.acreate(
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
    _finish(invocation, status=VoiceToolInvocation.Status.SUCCEEDED, result=result)
    record_audit_event(
        organisation=invocation.organisation,
        actor_type="ai",
        action="voice_tool.executed",
        resource_type="voice_tool_invocation",
        resource_id=str(invocation.id),
        metadata={"tool_name": tool_name},
    )


def _finish(
    invocation: VoiceToolInvocation,
    *,
    status: str,
    result: dict | None = None,
    error_code: str = "",
) -> None:
    """Sync helper for nesting inside ``_succeed``."""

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


async def _afinish(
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
    await invocation.asave(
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
    version = session.voice_agent_version
    config = (version.config if version is not None else None) or {}
    source_ids = [str(sid) for sid in (config.get("knowledge_source_ids") or []) if sid]
    matches = await provider.search(
        organisation=session.organisation,
        query=query,
        limit=3,
        source_ids=source_ids or None,
    )
    return {
        "query": query,
        "matches": [
            {
                "document_id": match.document_id,
                "source_id": match.source_id,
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

    from apps.voice_agents.prompting import compose_prompt

    name = str(payload.get("name") or "").strip()
    version = session.voice_agent_version
    if version is None:
        raise ValidationError("Voice session missing agent version.")
    config = VoiceAgentConfig.model_validate(version.config)
    match = next((s for s in config.sub_agents if s.name == name), None)
    if match is None:
        raise ValidationError(f"Unknown sub-agent: {name}")

    security = config.call_security_config
    composed = compose_prompt(
        system_prompt=match.system_prompt,
        mode=config.mode,
        language=config.language,
        locale=config.locale,
        tools=list(match.tools) or list(config.tools),
        escalation_config=config.escalation_config,
        sensitive_data_masking=bool(
            security.sensitive_data_masking if security else False
        ),
    )
    return {
        "status": "transferred",
        "sub_agent": match.name,
        "system_prompt": composed.for_mode(config.mode),
        "system_prompt_audio": composed.audio,
        "system_prompt_text": composed.text,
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
    version = session.voice_agent_version
    if version is None:
        raise ValidationError("Voice session missing agent version.")
    config = VoiceAgentConfig.model_validate(version.config)
    outcome = await request_human_handoff(
        interaction=session.interaction,
        queue_id=payload.get("queue_id"),
        default_queue_id=config.default_queue_id,
        reason=str(payload.get("reason", "")),
    )
    await _maybe_complete_workflow_agent(session=session, exit_reason="handoff")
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
    await _maybe_complete_workflow_agent(session=session, exit_reason="end_interaction")
    return {"status": "ended"}


async def _maybe_complete_workflow_agent(
    *, session: VoiceSession, exit_reason: str
) -> None:
    if not session.workflow_run_id:
        return
    from apps.workflows.services.agent_session import complete_agent_session

    try:
        await complete_agent_session(
            organisation_id=session.organisation_id,
            interaction_id=session.interaction_id,
            workflow_run_id=session.workflow_run_id,
            exit_reason=exit_reason,
        )
    except Exception:  # noqa: BLE001
        logger.exception(
            "workflow agent session signal failed session=%s reason=%s",
            session.id,
            exit_reason,
        )


_HANDLERS = {
    "search_approved_knowledge": _handle_knowledge,
    "verify_caller_identity": _handle_verify_identity,
    "get_support_case": _handle_get_support_case,
    "request_human_handoff": _handle_handoff,
    "end_interaction": _handle_end_interaction,
    "transfer_to_subagent": _handle_transfer_subagent,
}
