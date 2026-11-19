"""Internal APIs for DigitalAgentWorkflow Activities."""

from ninja import Router
from ninja.errors import HttpError

from apps.ai_core.decisions import decide_content_guardrails, decide_digital_route
from apps.common.exceptions import KoraError
from apps.common.org_path import require_body_matches_path
from apps.interactions.permissions import TemporalWorkerAuth
from apps.messaging.schemas import (
    DigitalDecideInput,
    DigitalEscalateInput,
    DigitalReplyInput,
    DigitalTraceInput,
)
from apps.messaging.services import agent as agent_svc

router = Router(tags=["messaging-internal"], auth=TemporalWorkerAuth())


def _http(exc: KoraError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


@router.post("/decide-guardrails", response={200: dict})
async def decide_guardrails(request, payload: DigitalDecideInput):
    require_body_matches_path(request, payload.organisation_id)
    decision = await decide_content_guardrails(body=payload.body)
    return {
        "blocked": decision.blocked,
        "reason": decision.reason,
        "source": decision.source,
        "confidence": decision.confidence,
        "trace": decision.trace,
        "reply": (
            "I can’t help with that. A teammate can assist if you need."
            if decision.blocked and decision.reason == "policy"
            else ""
        ),
    }


@router.post("/decide-route", response={200: dict})
async def decide_route(request, payload: DigitalDecideInput):
    require_body_matches_path(request, payload.organisation_id)
    decision = await decide_digital_route(body=payload.body)
    return {
        "route": decision.route,
        "confidence": decision.confidence,
        "source": decision.source,
        "trace": decision.trace,
    }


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
