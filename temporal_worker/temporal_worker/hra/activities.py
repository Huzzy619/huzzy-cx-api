"""Activities call Django. This process does not import Django or retry HTTP."""

from temporalio import activity

from temporal_worker.common.activity_http import activity_post


def _body(payload: dict, **extra) -> dict:
    body = {
        "request_id": payload["request_id"],
        "organisation_id": payload["organisation_id"],
        "correlation_id": payload.get("correlation_id") or "",
    }

    body.update(extra)
    return body


@activity.defn
async def validate_policy(payload: dict) -> dict:
    return await activity_post("/internal/actions/validate", _body(payload))


@activity.defn
async def open_approvals(payload: dict) -> dict:
    return await activity_post("/internal/actions/open", _body(payload))


@activity.defn
async def execute_ledger(payload: dict) -> dict:
    return await activity_post("/internal/actions/execute", _body(payload))


@activity.defn
async def reconcile_ledger(payload: dict) -> dict:
    return await activity_post("/internal/actions/reconcile", _body(payload))


@activity.defn
async def reject_action(payload: dict) -> dict:
    return await activity_post(
        "/internal/actions/reject",
        _body(payload, reason=payload.get("reason") or "signal"),
    )
