"""Sign webhook bodies the way a LiveKit server does."""

import base64
import hashlib
import hmac
import json
import time


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def webhook_token(body: bytes, *, api_key: str, api_secret: str) -> str:
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())

    payload = _b64url(
        json.dumps(
            {
                "iss": api_key,
                "exp": int(time.time()) + 300,
                "sha256": base64.b64encode(hashlib.sha256(body).digest()).decode(),
            }
        ).encode()
    )

    signing_input = f"{header}.{payload}".encode()
    signature = hmac.new(api_secret.encode(), signing_input, hashlib.sha256).digest()

    return f"{header}.{payload}.{_b64url(signature)}"


def signed_headers(body: bytes, *, api_key: str, api_secret: str) -> dict[str, str]:
    token = webhook_token(body, api_key=api_key, api_secret=api_secret)
    return {"Authorization": f"Bearer {token}"}
