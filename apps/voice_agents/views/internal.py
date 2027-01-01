"""Internal voice-worker routes."""

from uuid import UUID

from ninja import Router
from ninja.errors import HttpError

from apps.common.exceptions import IdvRequiredError, KoraError
from apps.common.http import kora_http
from apps.voice_agents.permissions import VoiceWorkerAuth
from apps.voice_agents.schemas import (
    CallOutcomeInput,
    CredentialInput,
    CredentialOutput,
    DialOutcomeInput,
    HandoffInput,
    HandoffOutput,
    KnowledgeSearchInput,
    KnowledgeSearchOutput,
    LiveLineInput,
    SessionEndInput,
    SessionEndOutput,
    SessionEventInput,
    SessionInitializeInput,
    SessionInitializeOutput,
    SupportCaseInput,
    SupportCaseOutput,
    TriageInput,
    TriageOutput,
    VerifyIdentityInput,
    VerifyIdentityOutput,
    VoiceToolRunInput,
)
from apps.voice_agents.services.control import (
    EndVoiceSessionService,
    InitializeVoiceSessionService,
    IssueSessionCredentialService,
    LoadVoiceSessionService,
    RecordLiveLineService,
    RecordVoiceSessionEventService,
    RunVoiceToolService,
)
from apps.voice_agents.services.handoff.triage import triage_voice_turn
from apps.voice_agents.services.sessions.background import (
    background_after_check,
    background_for,
)
from apps.voice_agents.services.sessions.identity_methods import (
    keypad_digits,
    rules_for,
)
from apps.voice_agents.services.tools.policy import split_tool_allowlist

router = Router(tags=["voice-internal"], auth=VoiceWorkerAuth())
discovery_router = Router(
    tags=["voice-discovery"], auth=VoiceWorkerAuth(allow_shared=True)
)


def _tool_error(result) -> None:
    if result.status == "denied":
        raise HttpError(403, "Tool not permitted for this session.")
    if result.status == "failed":
        if (result.output or {}).get("error") == "idv_required":
            raise IdvRequiredError("Identity verification is required.")
        raise HttpError(502, "Tool failed.")


@discovery_router.post("/credentials", response=CredentialOutput)
async def issue_credentials(request, payload: CredentialInput):
    """Issue a token that only works for one call, so the worker never acts with wider
    access than the call it is on.

    Used by: the voice worker, at the start of a call.
    """

    try:
        result = await IssueSessionCredentialService(
            payload=payload, principal=request.auth
        ).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    return CredentialOutput(
        token=result["token"],
        expires_at=result["expires_at"],
        organisation_id=result["organisation_id"],
        voice_agent_id=result["voice_agent_id"],
        session_id=result["session_id"],
        room_name=result["room_name"],
    )


@discovery_router.post("/sessions/initialize", response=SessionInitializeOutput)
async def initialize_session(request, payload: SessionInitializeInput):
    """Start the record of a call and return everything the worker needs to run it: the
    agent's published setup, tools and call details. A token that belongs to a call
    can't start another.

    Used by: the voice worker, when a call reaches it.
    """

    if request.auth.session_id is not None:
        raise HttpError(403, "A session credential cannot start another session.")

    try:
        session = await InitializeVoiceSessionService(payload=payload).process()
    except KoraError as exc:
        raise kora_http(exc) from exc

    from apps.voice_agents.services.sessions.facade import allowed_tools_for_session

    version = session.voice_agent_version
    if version is None:
        raise HttpError(500, "Voice session has no attached agent version.")

    config = version.config
    allowlist = [str(name) for name in allowed_tools_for_session(session)]

    from apps.voice_agents.services.tools.specs import (
        integration_proof_only,
        integration_tool_specs,
        integration_verified_only,
        organisation_tool_specs,
    )

    bound = [str(name) for name in config.get("integration_tools") or []]
    specs = await integration_tool_specs(
        organisation_id=session.organisation_id, names=bound
    )

    unverified, verified = split_tool_allowlist(
        allowlist,
        await integration_verified_only(
            organisation_id=session.organisation_id, names=bound
        ),
    )

    if session.knows_customer() and not session.is_verified():
        # Known by number only: some actions still need a real check.
        proof = await integration_proof_only(
            organisation_id=session.organisation_id, names=bound
        )
        verified = [name for name in verified if name not in proof]

    from apps.voice_agents.services.sessions.call_clock import (
        local_now,
        with_clock,
        with_section,
    )
    from apps.voice_agents.services.sessions.call_variables import (
        apply_call_variables,
        call_variables_for,
    )

    variables = await call_variables_for(
        payload.provider_call_id, session.organisation_id
    )
    config = apply_call_variables(config, variables)
    now = await local_now(
        organisation_id=session.organisation_id,
        contact_centre_id=session.interaction.contact_centre_id,
    )
    rules = await rules_for(session, config)
    config = with_section(with_clock(config, now), rules)
    config = with_section(config, await background_for(session))

    return SessionInitializeOutput(
        interaction_id=session.interaction_id,
        voice_session_id=session.id,
        organisation_id=session.organisation_id,
        voice_agent_version_id=version.id,
        config=config,
        allowed_tools=allowlist,
        unverified_tools=unverified,
        verified_tools=verified,
        customer_verified=(
            session.interaction.customer_verified or session.knows_customer()
        ),
        keypad_digits=keypad_digits(session.identity_method, allowlist),
        greeting=config.get("greeting", ""),
        language=session.language,
        model=str(config.get("model", "")),
        noise_cancellation=session.noise_cancellation,
        integration_tool_specs=specs
        + await organisation_tool_specs(
            organisation_id=session.organisation_id, tools=allowlist
        ),
    )


@router.post("/tools/knowledge", response=KnowledgeSearchOutput)
async def tool_knowledge(request, payload: KnowledgeSearchInput):
    """Search the agent's approved knowledge during a call.

    Used by: the voice worker, when the agent looks something up.
    """

    session = await LoadVoiceSessionService(
        voice_session_id=payload.voice_session_id, principal=request.auth
    ).process()
    result = await RunVoiceToolService(
        session=session,
        tool_name="search_approved_knowledge",
        idempotency_key=payload.idempotency_key,
        payload={"query": payload.query, "sub_agent": payload.sub_agent},
    ).process()
    if result.status == "denied":
        raise HttpError(403, "Tool not permitted for this session.")
    if result.status == "failed":
        raise HttpError(502, "Knowledge search failed.")

    return KnowledgeSearchOutput(**result.output)


@router.post("/tools/verify-identity", response=VerifyIdentityOutput)
async def tool_verify_identity(request, payload: VerifyIdentityInput):
    """Check who the caller is before private details are shared.

    Used by: the voice worker, during a call.
    """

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

    background = ""

    if result.output.get("status") == "verified":
        background = await background_after_check(session_id=session.pk)

    return VerifyIdentityOutput(**result.output, background=background)


@router.post("/tools/support-cases", response=SupportCaseOutput)
async def tool_support_cases(request, payload: SupportCaseInput):
    """Look up the caller's support cases. Creating a case here is refused.

    Used by: the voice worker, during a call.
    """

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
        message=output.get("message", ""),
    )


@router.post("/handoffs", response=HandoffOutput)
async def create_handoff(request, payload: HandoffInput):
    """Ask for a person to take over the call.

    Used by: nothing in this repository now. The voice worker hands over through
    ``/internal/routing/escalate``.
    """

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


@router.post("/tools/run", response={200: dict})
async def run_voice_tool(request, payload: VoiceToolRunInput):
    """Run any other tool the agent is allowed to use, once per idempotency key.

    Used by: the voice worker, during a call.
    """

    session = await LoadVoiceSessionService(
        voice_session_id=payload.voice_session_id, principal=request.auth
    ).process()
    result = await RunVoiceToolService(
        session=session,
        tool_name=payload.tool_name,
        idempotency_key=payload.idempotency_key,
        payload=payload.payload,
    ).process()

    _tool_error(result)

    return {"status": result.status, **(result.output or {})}


@router.post("/triage", response=TriageOutput)
async def triage_turn(request, payload: TriageInput):
    """Decide whether what the caller just said needs a person or a specialist.

    Used by: the voice worker, after a caller turn.
    """

    session = await LoadVoiceSessionService(
        voice_session_id=payload.voice_session_id, principal=request.auth
    ).process()
    result = await triage_voice_turn(
        session=session,
        transcript=payload.transcript,
        history=payload.history,
    )
    return TriageOutput(**result)


@router.post("/sessions/{voice_session_id}/events", response={202: dict})
async def record_event(request, voice_session_id: UUID, payload: SessionEventInput):
    """Add an event to the call's history.

    Used by: the voice worker, during a call. Shown on the conversation timeline
    (/app/interactions/[id]).
    """

    session = await LoadVoiceSessionService(
        voice_session_id=voice_session_id, principal=request.auth
    ).process()
    await RecordVoiceSessionEventService(session=session, payload=payload).process()
    return 202, {"status": "recorded"}


@router.post("/sessions/{voice_session_id}/lines", response={202: dict})
async def record_live_line(request, voice_session_id: UUID, payload: LiveLineInput):
    """A line said on the call, for whoever watches it live (AK06).

    Used by: the voice worker. Shown live on the supervisor floor and Intervene
    screens.
    """

    session = await LoadVoiceSessionService(
        voice_session_id=voice_session_id, principal=request.auth
    ).process()
    return 202, await RecordLiveLineService(session=session, payload=payload).process()


@router.post("/sessions/{voice_session_id}/start-egress", response={200: dict})
async def start_session_egress(request, voice_session_id: UUID):
    """Start recording after disclosure (disclosure-first policy).

    Used by: the voice worker, once the recording notice has been played.
    """

    session = await LoadVoiceSessionService(
        voice_session_id=voice_session_id, principal=request.auth
    ).process()

    from apps.telephony.services.livekit.recording import start_session_recording

    return await start_session_recording(session)


@router.post("/sessions/{voice_session_id}/dial-outcome", response={200: dict})
async def dial_outcome(request, voice_session_id: UUID, payload: DialOutcomeInput):
    """The agent reporting whether the number it dialled answered.

    Used by: the voice worker, on outbound calls.
    """

    session = await LoadVoiceSessionService(
        voice_session_id=voice_session_id, principal=request.auth
    ).process()

    from apps.campaigns.services.dialling.outcome import report_dial_outcome

    status = await report_dial_outcome(
        session=session,
        attempt_id=payload.attempt_id,
        status=payload.status,
        sip_status_code=payload.sip_status_code,
    )

    return {"attempt_status": status}


@router.post("/sessions/{voice_session_id}/call-outcome", response={202: dict})
async def call_outcome(request, voice_session_id: UUID, payload: CallOutcomeInput):
    """What happened on a call that a person placed themselves.

    Used by: the voice worker, on calls started from the direct call dock.
    """

    session = await LoadVoiceSessionService(
        voice_session_id=voice_session_id, principal=request.auth
    ).process()

    from apps.telephony.services.direct_calls.calls import ReportCallOutcomeService

    await ReportCallOutcomeService(session=session, outcome=payload.outcome).process()

    return 202, {"status": "recorded"}


@router.post("/sessions/{voice_session_id}/hangup", response={200: dict})
async def hang_up_session(request, voice_session_id: UUID):
    """End the media of this call, including any provider leg.

    Used by: the voice worker, when the agent ends the call.
    """

    session = await LoadVoiceSessionService(
        voice_session_id=voice_session_id, principal=request.auth
    ).process()

    if session.ai_leg_ended_at is not None:
        # A person has the call now; the assistant may not end it.
        return {"hung_up": False, "error": "handed_off"}

    from apps.voice_agents.services.sessions.hangup import hang_up_call

    return await hang_up_call(session)


@router.post("/sessions/{voice_session_id}/end", response=SessionEndOutput)
async def end_session(request, voice_session_id: UUID, payload: SessionEndInput):
    """Close the call's record with the reason it ended, which starts the post-call
    work.

    Used by: the voice worker, when a call finishes.
    """

    session = await LoadVoiceSessionService(
        voice_session_id=voice_session_id, principal=request.auth
    ).process()
    ended = await EndVoiceSessionService(
        session=session, reason=payload.reason
    ).process()
    return SessionEndOutput(voice_session_id=ended.id, status=ended.status)
