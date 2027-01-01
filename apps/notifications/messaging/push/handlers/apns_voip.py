"""APNs VoIP pushes (PushKit) for ringing iPhones (MOB-BE-34, M08).

FCM can't send PushKit pushes, so iPhones get voice offers straight from Apple:
HTTP/2, token auth with the team's ``.p8`` key, push type ``voip`` and topic
``<bundle id>.voip``. Development builds use Apple's sandbox gateway.

Every VoIP push must make the phone show a call (iOS rule), so the only message
sent here is the ring itself. Cancellations go through FCM as normal pushes.
"""

from __future__ import annotations

import json
import logging
import time

import httpx
import jwt
from django.conf import settings
from django.core.cache import cache

from apps.notifications.messaging.exceptions import (
    InvalidPushToken,
    ProviderError,
    ProviderNotConfiguredError,
)

logger = logging.getLogger(__name__)

PRODUCTION_HOST = "https://api.push.apple.com"
SANDBOX_HOST = "https://api.sandbox.push.apple.com"
TOKEN_CACHE_KEY = "messaging:apns:provider-token"
# Apple accepts a provider token for up to an hour; refresh a little earlier.
TOKEN_LIFETIME_SECONDS = 50 * 60
# Apple's reasons that mean "this token will never work again".
DEAD_TOKEN_REASONS = {"BadDeviceToken", "DeviceTokenNotForTopic", "Unregistered"}

BUNDLE_IDS = {
    "development": "cx.kora.app.dev",
    "staging": "cx.kora.app.staging",
    "production": "cx.kora.app",
}


def is_configured() -> bool:
    return bool(
        settings.APNS_AUTH_KEY and settings.APNS_KEY_ID and settings.APNS_TEAM_ID
    )


def _provider_token() -> str:
    cached = cache.get(TOKEN_CACHE_KEY)
    if cached:
        return cached

    if not is_configured():
        raise ProviderNotConfiguredError(
            "APNS_AUTH_KEY, APNS_KEY_ID or APNS_TEAM_ID is not set."
        )

    # .env files often hold the key on one line with literal "\n".
    key = str(settings.APNS_AUTH_KEY).replace("\\n", "\n")
    token = jwt.encode(
        {"iss": settings.APNS_TEAM_ID, "iat": int(time.time())},
        key,
        algorithm="ES256",
        headers={"kid": settings.APNS_KEY_ID},
    )

    cache.set(TOKEN_CACHE_KEY, token, timeout=TOKEN_LIFETIME_SECONDS)

    return token


def voip_request(device, message) -> tuple[str, dict, dict]:
    """URL, headers and body for one VoIP push. Pure, so tests can check it."""

    host = SANDBOX_HOST if device.app_environment == "development" else PRODUCTION_HOST
    bundle_id = BUNDLE_IDS.get(device.app_environment, BUNDLE_IDS["production"])
    headers = {
        "apns-push-type": "voip",
        "apns-topic": f"{bundle_id}.voip",
        "apns-priority": "10",
    }

    if message.ttl_seconds is not None:
        headers["apns-expiration"] = str(int(time.time()) + message.ttl_seconds)

    # The app reads the ring details straight from the top level of the payload.
    body = {"aps": {}, **message.data}
    return f"{host}/3/device/{device.token}", headers, body


class ApnsVoipHandler:
    name = "apns_voip"

    def send(self, device, message) -> str:
        url, headers, body = voip_request(device, message)
        headers["authorization"] = f"bearer {_provider_token()}"

        try:
            with httpx.Client(http2=True, timeout=10.0) as client:
                response = client.post(url, headers=headers, content=json.dumps(body))
        except httpx.HTTPError as exc:
            raise ProviderError(str(exc)) from exc

        if response.status_code == 200:
            return response.headers.get("apns-id", "")

        reason = _reason(response)
        if response.status_code == 410 or reason in DEAD_TOKEN_REASONS:
            raise InvalidPushToken(f"apns {response.status_code} {reason}")
        if reason in {"ExpiredProviderToken", "InvalidProviderToken"}:
            cache.delete(TOKEN_CACHE_KEY)

        logger.error("apns rejected status=%s reason=%s", response.status_code, reason)
        raise ProviderError(f"apns {response.status_code} {reason}")


def _reason(response: httpx.Response) -> str:
    try:
        return str(response.json().get("reason", ""))
    except ValueError:
        return ""
