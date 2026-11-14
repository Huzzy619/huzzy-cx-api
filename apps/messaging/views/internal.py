"""Internal APIs for DigitalAgentWorkflow Activities."""

from __future__ import annotations

from ninja import Router
from ninja.errors import HttpError

from apps.common.exceptions import KoraError
from apps.common.org_path import require_body_matches_path
from apps.interactions.permissions import TemporalWorkerAuth
from apps.messaging.schemas import (
    DigitalEscalateInput,
    DigitalReplyInput,
    DigitalTraceInput,
)
from apps.messaging.services import agent as agent_svc

router = Router(tags=["messaging-internal"], auth=TemporalWorkerAuth())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


@router.post("/reply", response={200: dict})
async def reply(request, payload: DigitalReplyInput):
    require_body_matches_path(request, payload.organisation_id)
    try:
        result = await agent_svc.reply(
            organisation_id=payload.organisation_id,
            interaction_id=payload.interaction_id,
            body=payload.body,
            idempotency_key=payload.idempotency_key,
            template_name=payload.template_name,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return result


@router.post("/escalate", response={200: dict})
async def escalate(request, payload: DigitalEscalateInput):
    require_body_matches_path(request, payload.organisation_id)
    try:
        result = await agent_svc.escalate(
            organisation_id=payload.organisation_id,
            interaction_id=payload.interaction_id,
            queue_id=payload.queue_id,
            reason=payload.reason,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return result


@router.post("/trace", response={200: dict})
async def trace(request, payload: DigitalTraceInput):
    require_body_matches_path(request, payload.organisation_id)
    try:
        result = await agent_svc.append_decision_trace(
            organisation_id=payload.organisation_id,
            interaction_id=payload.interaction_id,
            trace=payload.trace,
        )
    except KoraError as exc:
        raise _http(exc) from exc
    return result
