"""Voice-worker entry for Path A escalation."""

from __future__ import annotations

from uuid import UUID

from ninja import Router, Schema
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.routing.services import request_human_handoff
from apps.voice_agents.permissions import VoiceWorkerAuth
from apps.voice_agents.services.control import LoadVoiceSessionService

router = Router(tags=["routing-internal"], auth=VoiceWorkerAuth())


class EscalateInput(Schema):
    voice_session_id: UUID
    queue_id: UUID | None = None
    reason: str = ""


class EscalateOutput(Schema):
    status: str
    queue_id: UUID | None = None
    assignment_id: UUID | None = None
    agent_id: UUID | None = None
    overflow_action: str = ""
    fallback_message: str = ""


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


@router.post("/escalate", response=EscalateOutput)
async def escalate(request, payload: EscalateInput):
    session = await LoadVoiceSessionService(
        voice_session_id=payload.voice_session_id, principal=request.auth
    ).process()
    try:
        outcome = await request_human_handoff(
            interaction=session.interaction,
            queue_id=payload.queue_id,
            reason=payload.reason,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return EscalateOutput(
        status=outcome.status,
        queue_id=outcome.queue_id,
        assignment_id=outcome.assignment_id,
        agent_id=outcome.reserved_agent_id,
        overflow_action=outcome.overflow_action,
        fallback_message=outcome.fallback_message,
    )
