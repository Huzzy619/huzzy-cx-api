"""``Idempotency-Key`` for mutations a phone may retry over a flaky network (MOB-BE-05).

Covers accepting/rejecting offers, sending messages, wrap-up, approvals and
starting an intervention. A request with the header is processed once per
(user, organisation, route, key) for 24 hours:

- the first request claims the key (``SET NX``); a concurrent duplicate gets
  ``409 idempotency_in_progress``;
- a completed response (any status below 500) is stored and replayed to later
  duplicates with ``Idempotent-Replayed: true``;
- a 5xx releases the key so the client can retry;
- the same key with a different body gets ``422 idempotency_key_reused``.

The key is scoped to the caller's signature-verified token subject, so one user
can never receive another's stored response. Requests without the header, or
without a valid bearer token, pass through untouched (the view then answers as
usual). Redis trouble also passes through: idempotency is a safety net, not a gate.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re

from django.http import HttpResponse, JsonResponse

from apps.common import redis_sync
from apps.common.middleware import _DualModeMiddleware
from apps.identity.tokens import TokenError, decode_access_token

logger = logging.getLogger(__name__)

HEADER = "Idempotency-Key"
TTL_SECONDS = 24 * 60 * 60
CLAIM_SECONDS = 60
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_SEG = r"[^/]+"
ROUTES = tuple(
    re.compile(rf"^/api/v1/{_SEG}/{tail}/?$")
    for tail in (
        rf"workspace/offers/{_SEG}/(accept|reject)",
        rf"workspace/interactions/{_SEG}/wrap-up",
        rf"interactions/{_SEG}/messages",
        rf"interactions/{_SEG}/transfer",
        rf"interactions/{_SEG}/interventions",
        rf"interactions/{_SEG}/assignments/{_SEG}/(accept|reject)",
        rf"actions/{_SEG}/(approve|reject)",
    )
)


def covered(path: str) -> bool:
    return any(route.match(path) for route in ROUTES)


def _subject(request) -> str | None:
    raw = request.headers.get("Authorization", "")
    if raw[:7].lower() != "bearer " or raw[7:].startswith("kora_"):
        return None

    try:
        claims = decode_access_token(raw[7:].strip())
    except TokenError:
        return None

    if claims.get("token_kind") == "mfa_challenge":
        return None

    org = claims.get("org_id") or claims.get("organisation_id") or ""
    return f"{claims.get('sub')}:{org}"


class _Plan:
    """What to do with one request, decided before the view runs."""

    def __init__(self, request):
        self.redis_key: str | None = None
        self.fingerprint = ""
        key = request.headers.get(HEADER, "")
        if request.method != "POST" or not key or not covered(request.path):
            return

        if not _KEY_RE.match(key):
            self.reject = JsonResponse(
                {
                    "code": "invalid_idempotency_key",
                    "message": "Idempotency-Key must be 8-128 letters, digits, - or _.",
                },
                status=400,
            )
            return

        subject = _subject(request)
        if subject is None:
            return

        scope = hashlib.sha256(f"{subject}|{request.path}|{key}".encode()).hexdigest()
        self.redis_key = f"idem:{scope}"
        self.fingerprint = hashlib.sha256(request.body or b"").hexdigest()

    reject: HttpResponse | None = None


def _begin(plan: _Plan) -> HttpResponse | None:
    """Claim the key or answer from what is stored. None = run the view."""

    if plan.redis_key is None:
        return None

    try:
        client = redis_sync.client()
        claim = json.dumps({"state": "pending", "fingerprint": plan.fingerprint})
        if client.set(plan.redis_key, claim, nx=True, ex=CLAIM_SECONDS):
            return None

        stored = json.loads(client.get(plan.redis_key) or "null")
    except Exception:  # noqa: BLE001 - fall back to plain processing
        logger.warning("Idempotency store unavailable", exc_info=True)
        plan.redis_key = None
        return None

    if stored is None:  # expired between SET and GET: treat as new
        return _begin(plan)

    if stored.get("fingerprint") != plan.fingerprint:
        plan.redis_key = None
        return JsonResponse(
            {
                "code": "idempotency_key_reused",
                "message": "This Idempotency-Key was used with a different request.",
            },
            status=422,
        )

    if stored.get("state") == "pending":
        plan.redis_key = None
        return JsonResponse(
            {
                "code": "idempotency_in_progress",
                "message": "The original request is still being processed.",
            },
            status=409,
        )

    plan.redis_key = None

    response = HttpResponse(
        stored["body"].encode(),
        status=stored["status"],
        content_type=stored["content_type"],
    )

    response["Idempotent-Replayed"] = "true"

    return response


def _finish(plan: _Plan, response: HttpResponse) -> None:
    if plan.redis_key is None:
        return
    try:
        client = redis_sync.client()

        if response.status_code >= 500 or getattr(response, "streaming", False):
            client.delete(plan.redis_key)
            return

        client.set(
            plan.redis_key,
            json.dumps(
                {
                    "state": "done",
                    "fingerprint": plan.fingerprint,
                    "status": response.status_code,
                    "content_type": response.get("Content-Type", "application/json"),
                    "body": response.content.decode("utf-8", errors="replace"),
                }
            ),
            ex=TTL_SECONDS,
        )
    except Exception:  # noqa: BLE001 - the response itself already succeeded
        logger.warning("Could not store idempotent response", exc_info=True)


class IdempotencyMiddleware(_DualModeMiddleware):
    def handle(self, request, get_response):
        plan = _Plan(request)
        if plan.reject is not None:
            return plan.reject

        early = _begin(plan)
        if early is not None:
            return early

        response = get_response(request)
        _finish(plan, response)

        return response

    async def ahandle(self, request, get_response):
        plan = _Plan(request)
        if plan.reject is not None:
            return plan.reject

        early = await asyncio.to_thread(_begin, plan)
        if early is not None:
            return early

        response = await get_response(request)
        await asyncio.to_thread(_finish, plan, response)

        return response
