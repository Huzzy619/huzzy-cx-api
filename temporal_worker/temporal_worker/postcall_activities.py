"""Activities call Django. This process does not import Django or retry HTTP."""

from __future__ import annotations

from temporalio import activity

from temporal_worker import kora_http


async def _post(path: str, body: dict) -> dict:
    return await kora_http.post(
        path, body, token=kora_http.worker_token(), timeout=20.0
    )


def _body(payload: dict) -> dict:
    return {
        "interaction_id": payload["interaction_id"],
        "organisation_id": payload["organisation_id"],
        "correlation_id": payload.get("correlation_id") or "",
    }


@activity.defn
async def ensure_transcript_redacted(payload: dict) -> dict:
    return await _post("/internal/postcall/redact", _body(payload))


@activity.defn
async def extract_core_wrapup(payload: dict) -> dict:
    return await _post("/internal/postcall/extract", _body(payload))


@activity.defn
async def push_summary_ready(payload: dict) -> dict:
    return await _post("/internal/postcall/summary-ready", _body(payload))


@activity.defn
async def extract_deep(payload: dict) -> dict:
    return await _post("/internal/postcall/deep", _body(payload))


@activity.defn
async def grade_qa(payload: dict) -> dict:
    return await _post("/internal/postcall/qa", _body(payload))


@activity.defn
async def finalize_postcall(payload: dict) -> dict:
    return await _post("/internal/postcall/finalize", _body(payload))


@activity.defn
async def queue_ready() -> str:
    return "ready"
