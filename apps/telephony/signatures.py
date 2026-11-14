"""Webhook signature verification helpers.

Carriers that sign with a shared secret use an HMAC-SHA256 hex digest over
the raw body. LiveKit webhooks are verified with ``livekit.api.WebhookReceiver``
in the LiveKit adapter, not here.
"""

from __future__ import annotations

import base64
import hashlib
import hmac


class SignatureError(Exception):
    """Raised when a webhook signature is missing, malformed or invalid."""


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
