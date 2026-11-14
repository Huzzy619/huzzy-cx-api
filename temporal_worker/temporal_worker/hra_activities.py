"""Activities call Django. This process does not import Django or retry HTTP."""

from __future__ import annotations

from temporalio import activity

from temporal_worker import kora_http


async def _post(path: str, body: dict) -> dict:
    return await kora_http.post(
        path, body, token=kora_http.worker_token(), timeout=20.0
    )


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
    return await _post("/internal/actions/validate", _body(payload))


@activity.defn
async def open_approvals(payload: dict) -> dict:
    return await _post("/internal/actions/open", _body(payload))


@activity.defn
async def execute_ledger(payload: dict) -> dict:
    return await _post("/internal/actions/execute", _body(payload))


@activity.defn
async def reconcile_ledger(payload: dict) -> dict:
    return await _post("/internal/actions/reconcile", _body(payload))


@activity.defn
async def reject_action(payload: dict) -> dict:
    return await _post(
        "/internal/actions/reject",
        _body(payload, reason=payload.get("reason") or "signal"),
    )
