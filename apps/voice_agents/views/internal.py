"""Internal voice-worker routes."""

from __future__ import annotations

from uuid import UUID

from ninja import Router
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.voice_agents.permissions import VoiceWorkerAuth
from apps.voice_agents.schemas import (
    CredentialInput,
    CredentialOutput,
    HandoffInput,
    HandoffOutput,
    KnowledgeSearchInput,
    KnowledgeSearchOutput,
    SessionEndInput,
    SessionEndOutput,
    SessionEventInput,
    SessionInitializeInput,
    SessionInitializeOutput,
    SupportCaseInput,
    SupportCaseOutput,
    TransactionStatusInput,
    TransactionStatusOutput,
    VerifyIdentityInput,
    VerifyIdentityOutput,
)
from apps.voice_agents.services.control import (
    EndVoiceSessionService,
    InitializeVoiceSessionService,
    IssueSessionCredentialService,
    LoadVoiceSessionService,
    RecordVoiceSessionEventService,
    RunVoiceToolService,
)

router = Router(tags=["voice-internal"], auth=VoiceWorkerAuth())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


def _tool_error(result) -> None:
    if result.status == "denied":
        raise HttpError(403, "Tool not permitted for this session.")
    if result.status == "failed":
        raise HttpError(502, "Tool failed.")


@router.post("/credentials", response=CredentialOutput)
async def issue_credentials(request, payload: CredentialInput):
    try:
        result = await IssueSessionCredentialService(
            payload=payload, principal=request.auth
        ).process()
    except KoraError as exc:
        raise _http(exc) from exc
    return CredentialOutput(
        token=result["token"],
        expires_at=result["expires_at"],
        organisation_id=result["organisation_id"],
        voice_agent_id=result["voice_agent_id"],
        session_id=result["session_id"],
        room_name=result["room_name"],
    )


@router.post("/sessions/initialize", response=SessionInitializeOutput)
async def initialize_session(request, payload: SessionInitializeInput):
    try:
        session = await InitializeVoiceSessionService(payload=payload).process()
    except KoraError as exc:
        raise _http(exc) from exc
    config = session.voice_agent_version.config
    return SessionInitializeOutput(
        interaction_id=session.interaction_id,
        voice_session_id=session.id,
        organisation_id=session.organisation_id,
        voice_agent_version_id=session.voice_agent_version_id,
        config=config,
        allowed_tools=list(config.get("tools", [])),
        greeting=config.get("greeting", ""),
        language=session.language,
    )


@router.post("/tools/knowledge", response=KnowledgeSearchOutput)
async def tool_knowledge(request, payload: KnowledgeSearchInput):
    session = await LoadVoiceSessionService(
        voice_session_id=payload.voice_session_id, principal=request.auth
    ).process()
    result = await RunVoiceToolService(
        session=session,
        tool_name="search_approved_knowledge",
        idempotency_key=payload.idempotency_key,
        payload={"query": payload.query},
    ).process()
    if result.status == "denied":
        raise HttpError(403, "Tool not permitted for this session.")
    if result.status == "failed":
        raise HttpError(502, "Knowledge search failed.")
    return KnowledgeSearchOutput(**result.output)


@router.post("/tools/verify-identity", response=VerifyIdentityOutput)
async def tool_verify_identity(request, payload: VerifyIdentityInput):
    session = await LoadVoiceSessionService(
        voice_session_id=payload.voice_session_id, principal=request.auth
    ).process()
    result = await RunVoiceToolService(
        session=session,
        tool_name="verify_caller_identity",
        idempotency_key=payload.idempotency_key,
        payload={"factor": payload.factor, "method": payload.method},
    ).process()
    if result.status == "denied":
        raise HttpError(403, "Tool not permitted for this session.")
    if result.status == "failed":
        raise HttpError(502, "Identity verification failed.")
    return VerifyIdentityOutput(**result.output)


@router.post("/tools/transaction-status", response=TransactionStatusOutput)
async def tool_transaction_status(request, payload: TransactionStatusInput):
    session = await LoadVoiceSessionService(
        voice_session_id=payload.voice_session_id, principal=request.auth
    ).process()
    result = await RunVoiceToolService(
        session=session,
        tool_name="get_transaction_status",
        idempotency_key=payload.idempotency_key,
        payload={"transaction_reference": payload.transaction_reference},
    ).process()
    if result.status == "denied":
        raise HttpError(403, "Tool not permitted for this session.")
    if result.status == "failed":
        raise HttpError(502, "Transaction lookup failed.")
    return TransactionStatusOutput(**result.output)


@router.post("/tools/support-cases", response=SupportCaseOutput)
async def tool_support_cases(request, payload: SupportCaseInput):
    session = await LoadVoiceSessionService(
        voice_session_id=payload.voice_session_id, principal=request.auth
    ).process()
    if payload.subject:
        raise HttpError(
            422,
            "Creating support cases is not enabled; use get by reference only.",
        )
    result = await RunVoiceToolService(
        session=session,
        tool_name="get_support_case",
        idempotency_key=payload.idempotency_key,
        payload={"reference": payload.reference or ""},
    ).process()
    if result.status == "denied":
        raise HttpError(403, "Tool not permitted for this session.")
    if result.status == "failed":
        raise HttpError(502, "Support case lookup failed.")
    output = result.output
    if not output.get("found"):
        raise HttpError(404, "Support case not found.")
    return SupportCaseOutput(
        reference=output.get("reference", ""),
        subject=output.get("subject", ""),
        status=output.get("status", ""),
        created_via=output.get("created_via", "voice"),
    )


@router.post("/handoffs", response=HandoffOutput)
async def create_handoff(request, payload: HandoffInput):
    session = await LoadVoiceSessionService(
        voice_session_id=payload.voice_session_id, principal=request.auth
    ).process()
    result = await RunVoiceToolService(
        session=session,
        tool_name="request_human_handoff",
        idempotency_key=f"handoff:{session.id}",
        payload={"queue_id": payload.queue_id, "reason": payload.reason},
    ).process()
    if result.status == "denied":
        raise HttpError(403, "Tool not permitted for this session.")
    if result.status == "failed":
        raise HttpError(502, "Handoff failed.")
    return HandoffOutput(**result.output)


@router.post("/sessions/{voice_session_id}/events", response={202: dict})
async def record_event(request, voice_session_id: UUID, payload: SessionEventInput):
    session = await LoadVoiceSessionService(
        voice_session_id=voice_session_id, principal=request.auth
    ).process()
    await RecordVoiceSessionEventService(session=session, payload=payload).process()
    return 202, {"status": "recorded"}


@router.post("/sessions/{voice_session_id}/end", response=SessionEndOutput)
async def end_session(request, voice_session_id: UUID, payload: SessionEndInput):
    session = await LoadVoiceSessionService(
        voice_session_id=voice_session_id, principal=request.auth
    ).process()
    ended = await EndVoiceSessionService(
        session=session, reason=payload.reason
    ).process()
    return SessionEndOutput(voice_session_id=ended.id, status=ended.status)
