"""Outbox events for high-risk action lifecycle."""

from apps.actions.models import ActionRequest
from apps.common.outbox import write_outbox_event

_TERMINAL_EVENTS = {
    ActionRequest.Status.SUCCEEDED: "high_risk_action.succeeded",
    ActionRequest.Status.FAILED: "high_risk_action.failed",
    ActionRequest.Status.UNKNOWN: "high_risk_action.unknown",
    ActionRequest.Status.REJECTED: "high_risk_action.rejected",
}


def emit_terminal(request: ActionRequest) -> None:
    status = ActionRequest.Status(request.status)
    event_type = _TERMINAL_EVENTS.get(status)
    if not event_type:
        return

    write_outbox_event(
        organisation=request.organisation,
        aggregate_type="action_request",
        aggregate_id=request.id,
        event_type=event_type,
        payload={
            "request_id": str(request.id),
            "code": request.definition.code if request.definition_id else "",
            "amount": str(request.amount),
            "currency": request.currency,
            "status": request.status,
        },
        correlation_id=request.correlation_id,
    )
