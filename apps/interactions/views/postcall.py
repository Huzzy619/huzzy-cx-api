"""Internal routes the post-call workflow calls. No public workflow start."""

from collections.abc import Awaitable, Callable
from typing import Any

from ninja import Router

from apps.common.exceptions import KoraError
from apps.common.http import kora_http
from apps.common.org_path import require_body_matches_path
from apps.interactions.permissions import TemporalWorkerAuth
from apps.interactions.schemas import PostcallIn
from apps.interactions.services.postcall import (
    ensure_transcript_redacted,
    extract_core_wrapup,
    extract_deep,
    finalize_postcall,
    grade_qa,
    push_summary_ready,
)

router = Router(tags=["postcall-internal"], auth=TemporalWorkerAuth())


async def _run(
    request: Any,
    func: Callable[..., Awaitable[dict]],
    payload: PostcallIn,
) -> dict:
    require_body_matches_path(request, payload.organisation_id)
    try:
        return await func(
            interaction_id=payload.interaction_id,
            organisation_id=payload.organisation_id,
        )
    except KoraError as exc:
        raise kora_http(exc) from exc


@router.post("/redact", response={200: dict})
async def redact(request, payload: PostcallIn):
    return await _run(request, ensure_transcript_redacted, payload)


@router.post("/extract", response={200: dict})
async def extract(request, payload: PostcallIn):
    return await _run(request, extract_core_wrapup, payload)


@router.post("/summary-ready", response={200: dict})
async def summary_ready(request, payload: PostcallIn):
    return await _run(request, push_summary_ready, payload)


@router.post("/deep", response={200: dict})
async def deep(request, payload: PostcallIn):
    return await _run(request, extract_deep, payload)


@router.post("/qa", response={200: dict})
async def qa(request, payload: PostcallIn):
    return await _run(request, grade_qa, payload)


@router.post("/finalize", response={200: dict})
async def finalize(request, payload: PostcallIn):
    return await _run(request, finalize_postcall, payload)
