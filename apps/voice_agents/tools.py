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
from functools import partial

from django.utils import timezone

from apps.audit.models import record_audit_event
from apps.common.db import atomic_core
from apps.common.exceptions import KoraError, ValidationError
from apps.integrations.services import get_support_case
from apps.routing.services import request_human_handoff
from apps.voice_agents.models import VoiceSession, VoiceToolInvocation
from apps.voice_agents.providers import get_knowledge_provider
from apps.voice_agents.schemas import VERIFICATION_REQUIRED_TOOLS, VoiceAgentConfig
from apps.voice_agents.services.sessions.facade import (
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
    """Run a built-in or connected tool for a live conversation.

    The call is recorded first, so a repeated key gets the first answer. Whether
    the tool is allowed is checked again even for a repeat, because the caller's
    identity may have changed since. A known error becomes a result the agent can
    talk about. Anything else is recorded and raised.
    """

    session = await VoiceSession.objects.select_related(
        "organisation", "interaction", "voice_agent_version", "verified_customer"
    ).aget(pk=session.pk)
    denial = _denial_reason(session, tool_name)

    invocation, created = await _record_invocation(
        session=session,
        tool_name=tool_name,
        idempotency_key=idempotency_key,
        payload=payload,
    )

    if denial is not None:
        return await _deny(invocation, denial)
    if not created:
        return _replayed_result(invocation)

    version = session.voice_agent_version
    if version is None:
        return await _fail(invocation, "missing_agent_version")

    handler = _resolve_handler(tool_name, version.config or {})
    if handler is None:
        return await _fail(invocation, "unknown_tool")

    try:
        output = await handler(session=session, payload=payload)
    except KoraError as exc:
        return await _fail(invocation, exc.code)
    except BaseException:
        # Includes a cancelled request: never leave the invocation unfinished.
        await _fail(invocation, "tool_failed")
        raise

    await _succeed(invocation, tool_name=tool_name, result=output)
    return VoiceToolResult(
        status="succeeded", output=output, invocation_id=invocation.id
    )


def _denial_reason(session: VoiceSession, tool_name: str) -> str | None:
    """Why this session may not call the tool, or None when it may."""

    if tool_name not in allowed_tools_for_session(session):
        return "tool_not_enabled"
    if tool_name in VERIFICATION_REQUIRED_TOOLS and not session.knows_customer():
        return "identity_not_verified"

    return None


async def _deny(invocation: VoiceToolInvocation, reason: str) -> VoiceToolResult:
    if invocation.status == VoiceToolInvocation.Status.REQUESTED:
        await _afinish(
            invocation,
            status=VoiceToolInvocation.Status.DENIED,
            error_code=reason,
        )

    return VoiceToolResult(
        status="denied", output={"error": reason}, invocation_id=invocation.id
    )


async def _fail(invocation: VoiceToolInvocation, error_code: str) -> VoiceToolResult:
    output = {"error": error_code}
    await _afinish(
        invocation,
        status=VoiceToolInvocation.Status.FAILED,
        error_code=error_code,
        result=output,
    )
    return VoiceToolResult(status="failed", output=output, invocation_id=invocation.id)


def _replayed_result(invocation: VoiceToolInvocation) -> VoiceToolResult:
    """A repeated key never runs the tool again: it reports the first call."""

    if invocation.status == VoiceToolInvocation.Status.SUCCEEDED:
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

    return VoiceToolResult(
        status="failed",
        output={"error": "tool_in_progress"},
        invocation_id=invocation.id,
    )


def _resolve_handler(
    tool_name: str, config: dict
) -> Callable[..., Awaitable[dict]] | None:
    handler = _HANDLERS.get(tool_name)
    if handler is None and tool_name in (config.get("integration_tools") or []):
        return partial(_handle_integration_tool, tool_name=tool_name)

    return handler


async def _record_invocation(
    *,
    session: VoiceSession,
    tool_name: str,
    idempotency_key: str,
    payload: dict,
) -> tuple[VoiceToolInvocation, bool]:
    """The invocation for this key, and whether this call is the one that made it."""

    return await VoiceToolInvocation.objects.aget_or_create(
        organisation=session.organisation,
        idempotency_key=idempotency_key,
        defaults={
            "voice_session": session,
            "interaction": session.interaction,
            "tool_name": tool_name,
            "status": VoiceToolInvocation.Status.REQUESTED,
            "input_digest": _digest(payload),
        },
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


_FINISH_FIELDS = ["status", "result", "error_code", "completed_at", "updated_at"]


def _mark_finished(
    invocation: VoiceToolInvocation,
    *,
    status: str,
    result: dict | None,
    error_code: str,
) -> None:
    invocation.status = status
    invocation.result = result or {}
    invocation.error_code = error_code
    invocation.completed_at = timezone.now()


def _finish(
    invocation: VoiceToolInvocation,
    *,
    status: str,
    result: dict | None = None,
    error_code: str = "",
) -> None:
    """Sync helper for nesting inside ``_succeed``."""

    _mark_finished(invocation, status=status, result=result, error_code=error_code)
    invocation.save(update_fields=_FINISH_FIELDS)


async def _afinish(
    invocation: VoiceToolInvocation,
    *,
    status: str,
    result: dict | None = None,
    error_code: str = "",
) -> None:
    _mark_finished(invocation, status=status, result=result, error_code=error_code)
    await invocation.asave(update_fields=_FINISH_FIELDS)


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


def find_sub_agent(config: dict, name: str) -> dict | None:
    """The configured sub-agent with this name, matched without case."""

    wanted = (name or "").strip().casefold()
    if not wanted:
        return None

    for sub in config.get("sub_agents") or []:
        if str(sub.get("name") or "").strip().casefold() == wanted:
            return sub

    return None


def knowledge_sources_for(config: dict, sub_agent: str = "") -> list[str]:
    """Knowledge sources a search may use.

    The active sub-agent's own sources when it has any, otherwise the agent's.
    The name comes from the caller of the tool, but the sources always come
    from the published config, so a search can never reach other sources.
    """

    sub = find_sub_agent(config, sub_agent)
    if sub and sub.get("knowledge_source_ids"):
        chosen = sub["knowledge_source_ids"]
    else:
        chosen = config.get("knowledge_source_ids") or []

    return [str(sid) for sid in chosen if sid]


async def _handle_knowledge(*, session: VoiceSession, payload: dict) -> dict:
    query = str(payload.get("query", ""))
    provider = get_knowledge_provider()
    version = session.voice_agent_version
    config = (version.config if version is not None else None) or {}
    source_ids = knowledge_sources_for(config, str(payload.get("sub_agent") or ""))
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
    from apps.integrations.services.tools.execute import execute_tool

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
        # The agent reads out ``reference``; the internal ID is not for callers.
        "result": {
            key: value
            for key, value in (result.structured_result or {}).items()
            if key != "action_request_id"
        },
        "speech_hint": result.speech_hint,
    }


def compose_subagent(config: dict, name: str) -> dict:
    """The transfer result for one of the agent's sub-agents.

    Shared by live calls and text tests, so both switch prompts the same way.
    """

    from apps.voice_agents.prompting import compose_prompt

    parsed = VoiceAgentConfig.model_validate(config)
    wanted = name.strip().casefold()
    match = next(
        (s for s in parsed.sub_agents if s.name.strip().casefold() == wanted), None
    )
    if match is None:
        raise ValidationError(f"Unknown sub-agent: {name}")

    security = parsed.call_security_config
    composed = compose_prompt(
        system_prompt=match.system_prompt,
        mode=parsed.mode,
        language=parsed.language,
        locale=parsed.locale,
        escalation_config=parsed.escalation_config,
        sensitive_data_masking=bool(
            security.sensitive_data_masking if security else False
        ),
    )

    return {
        "status": "transferred",
        "sub_agent": match.name,
        "system_prompt": composed.for_mode(parsed.mode),
        "system_prompt_audio": composed.audio,
        "system_prompt_text": composed.text,
        "tools": list(match.tools),
        "knowledge_source_ids": [str(x) for x in match.knowledge_source_ids],
        "message": f"Now handling as sub-agent '{match.name}'.",
    }


async def _handle_transfer_subagent(*, session: VoiceSession, payload: dict) -> dict:
    """Swap instructions to a named sub-agent (same session)."""

    version = session.voice_agent_version
    if version is None:
        raise ValidationError("Voice session missing agent version.")

    return compose_subagent(version.config, str(payload.get("name") or ""))


CALLER_NOT_RECOGNISED_MESSAGE = (
    "The number this caller is calling from is not linked to a customer "
    "record, so their code could not be checked. Do not ask for the code "
    "again. Tell them you can't find an account linked to this number, and "
    "offer the branch, the mobile app or a human colleague."
)

VERIFICATION_UNAVAILABLE_MESSAGE = (
    "Caller verification is not working right now, so their code could not be "
    "checked. It was not a wrong code. Do not ask for the code again. Apologise, "
    "say you can't verify callers at the moment, and offer a human colleague or "
    "help with general questions."
)

# What to tell the agent when no code was checked.
UNCHECKED_MESSAGES = {
    "not_recognised": CALLER_NOT_RECOGNISED_MESSAGE,
    "unavailable": VERIFICATION_UNAVAILABLE_MESSAGE,
    "locked_out": "I can't verify that here. Let me pass you to a colleague.",
    "code_expired": (
        "No code is waiting, or it ran out. Offer to send a new one: call this again "
        "without a code."
    ),
}

FIRST_STEP_MESSAGES = {
    "code_sent": (
        "A code was texted to the number the business has on file. Ask the customer to "
        "read it out, then call this again with it. It works for 5 minutes."
    ),
    "number_needed": ("Ask for their customer number, then call this again with it."),
}
TEST_CODE_SENT = (
    "This is a test, so no text was sent. Say so, and ask them to use the code "
    "123456. Then call this again with the code they give."
)


async def _handle_verify_identity(*, session: VoiceSession, payload: dict) -> dict:
    result = await verify_caller_identity(
        session=session,
        factor=str(payload.get("factor", "")),
        method=str(payload.get("method", "factor")),
    )

    messages = {
        "verified": "Identity verified.",
        "failed": "I couldn't verify those details.",
        **UNCHECKED_MESSAGES,
        **FIRST_STEP_MESSAGES,
    }

    if session.interaction.is_simulation:
        messages["code_sent"] = TEST_CODE_SENT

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

    from apps.tickets.services.following import describe_ticket

    return await describe_ticket(case, live=not session.interaction.is_simulation)


async def _handle_recall(*, session: VoiceSession, payload: dict) -> dict:
    from apps.voice_agents.services.sessions.background import recall

    return await recall(session)


async def _handle_raise_ticket(*, session: VoiceSession, payload: dict) -> dict:
    from apps.voice_agents.services.tools.ticket_tool import raise_from_call

    return await raise_from_call(session=session, payload=payload)


async def _handle_handoff(*, session: VoiceSession, payload: dict) -> dict:
    version = session.voice_agent_version
    if version is None:
        raise ValidationError("Voice session missing agent version.")

    outcome = await request_human_handoff(
        interaction=session.interaction,
        queue_id=payload.get("queue_id"),
        default_queue_id=default_queue_for(session),
        reason=str(payload.get("reason", "")),
    )
    if outcome.status != "rejected":
        await on_handoff(session=session, reason=str(payload.get("reason", "")))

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
    await complete_workflow_agent(session=session, exit_reason="end_interaction")
    return {"status": "ended"}


def default_queue_for(session: VoiceSession):
    """The agent's default handoff queue, or None."""

    version = session.voice_agent_version
    if version is None:
        return None

    return VoiceAgentConfig.model_validate(version.config).default_queue_id


async def on_handoff(*, session: VoiceSession, reason: str) -> None:
    """The call left the agent for people: queued, reserved or transferred.

    A workflow takes its handoff edge, and the agent's escalation contacts
    get an email.
    """

    from apps.voice_agents.services.handoff.escalation_email import (
        queue_escalation_email,
    )

    await complete_workflow_agent(session=session, exit_reason="handoff")
    await queue_escalation_email(session=session, reason=reason)


async def complete_workflow_agent(*, session: VoiceSession, exit_reason: str) -> None:
    if not session.workflow_run_id:
        return

    from apps.workflows.services.execution.agent_session import complete_agent_session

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
    "raise_ticket": _handle_raise_ticket,
    "recall_past_conversations": _handle_recall,
    "request_human_handoff": _handle_handoff,
    "end_interaction": _handle_end_interaction,
    "transfer_to_subagent": _handle_transfer_subagent,
}
