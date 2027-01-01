"""Voice-worker entry for Path A escalation."""

from ninja import Router

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.routing.schemas import EscalateInput, EscalateOutput
from apps.routing.services import request_human_handoff
from apps.voice_agents.permissions import VoiceWorkerAuth
from apps.voice_agents.services.control import LoadVoiceSessionService
from apps.voice_agents.services.handoff.triage import record_handoff_outcome
from apps.voice_agents.tools import default_queue_for, on_handoff

router = Router(tags=["routing-internal"], auth=VoiceWorkerAuth())


@router.post("/escalate", response=EscalateOutput)
async def escalate(request, payload: EscalateInput):
    """Hand a live call to a queue, with the reason and a summary for the person who
    takes it.

    Used by: the voice worker. The offer shows in Omnichannel and the mobile Desk.
    """

    session = await LoadVoiceSessionService(
        voice_session_id=payload.voice_session_id, principal=request.auth
    ).process()

    try:
        outcome = await request_human_handoff(
            interaction=session.interaction,
            queue_id=payload.queue_id,
            default_queue_id=default_queue_for(session),
            reason=payload.reason,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc

    await record_handoff_outcome(session_id=session.pk, status=outcome.status)

    if outcome.status != "rejected":
        # The call left the agent node: let a workflow take its handoff edge.
        await on_handoff(session=session, reason=payload.reason)

    return EscalateOutput(
        status=outcome.status,
        queue_id=outcome.queue_id,
        assignment_id=outcome.assignment_id,
        agent_id=outcome.reserved_agent_id,
        overflow_action=outcome.overflow_action,
        fallback_message=outcome.fallback_message,
    )
