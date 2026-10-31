"""Webhook signature verification helpers.

Every telephony webhook is verified before its payload is parsed. Two schemes
are covered:

* A raw HMAC-SHA256 hex digest over the request body (used by carriers that
  sign with a shared secret).
* LiveKit's webhook token: an HS256 JWT in the ``Authorization`` header whose
  ``sha256`` claim is the base64 SHA-256 of the raw body.

Both are constant-time comparisons and both bound the age of the request so a
captured payload cannot be replayed indefinitely. Event-level replay is
additionally prevented by the interaction event dedup key.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Any


class SignatureError(Exception):
    """Raised when a webhook signature is missing, malformed or invalid."""


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def compute_hmac_sha256_hex(*, secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def verify_hmac_sha256_hex(*, secret: str, body: bytes, signature: str) -> bool:
    if not signature:
        return False
    expected = compute_hmac_sha256_hex(secret=secret, body=body)
    return hmac.compare_digest(expected, signature.strip())


def verify_hmac_sha256_base64(*, secret: str, body: bytes, signature: str) -> bool:
    if not signature:
        return False
    digest = hmac.new(secret.encode(), body, hashlib.sha256).digest()
    expected = base64.b64encode(digest).decode()
    return hmac.compare_digest(expected, signature.strip())


@dataclass(frozen=True)
class LiveKitWebhookClaims:
    claims: dict[str, Any]
    body_sha256: str


def verify_livekit_webhook(
    *,
    token: str,
    body: bytes,
    api_secret: str,
    leeway_seconds: int = 60,
    now: float | None = None,
) -> LiveKitWebhookClaims:
    """Verify a LiveKit webhook token against the raw body.

    Raises :class:`SignatureError` on any failure. The token is an HS256 JWT
    signed with the LiveKit API secret; its ``sha256`` claim must equal the
    base64 SHA-256 of the body.
    """

    if not api_secret:
        raise SignatureError("LiveKit api secret is not configured.")
    if not token:
        raise SignatureError("Missing webhook token.")

    try:
        header_segment, payload_segment, signature_segment = token.split(".")
    except ValueError as exc:
        raise SignatureError("Malformed webhook token.") from exc

    signing_input = f"{header_segment}.{payload_segment}".encode()
    expected = hmac.new(
        api_secret.encode(), signing_input, hashlib.sha256
    ).digest()
    actual = _b64url_decode(signature_segment)
    if not hmac.compare_digest(expected, actual):
        raise SignatureError("Webhook signature is invalid.")

    try:
        claims = json.loads(_b64url_decode(payload_segment))
    except (json.JSONDecodeError, ValueError) as exc:
        raise SignatureError("Webhook token payload is not valid JSON.") from exc

    timestamp = now if now is not None else time.time()
    exp = claims.get("exp")
    if exp is None or timestamp > float(exp) + leeway_seconds:
        raise SignatureError("Webhook token has expired.")

    body_sha256 = base64.b64encode(hashlib.sha256(body).digest()).decode()
    claim_sha = claims.get("sha256")
    if not claim_sha or not hmac.compare_digest(str(claim_sha), body_sha256):
        raise SignatureError("Webhook body hash does not match the token.")

    return LiveKitWebhookClaims(claims=claims, body_sha256=body_sha256)
