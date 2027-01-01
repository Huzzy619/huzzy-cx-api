"""APNs Live Activity pushes (MOB-BE-34, M12).

Live Activities are updated by Apple directly (FCM can't): push type
``liveactivity``, topic ``<bundle id>.push-type.liveactivity``. The same team
key as VoIP signs them (``apns_voip._provider_token``).

Two kinds of token: the phone's push-to-start token (starts an activity) and
each running activity's own update token (updates and ends it).
"""

from __future__ import annotations

import json
import logging

import httpx
from django.core.cache import cache

from apps.notifications.messaging.exceptions import InvalidPushToken, ProviderError
from apps.notifications.messaging.push.handlers import apns_voip

logger = logging.getLogger(__name__)

# Apple's budget: priority 10 is for updates the person should see now, 5 for the rest.
URGENT = 10
QUIET = 5


def is_configured() -> bool:
    return apns_voip.is_configured()


def live_activity_request(
    *, token: str, app_environment: str, body: dict, priority: int = URGENT
) -> tuple[str, dict, dict]:
    """URL, headers and body for one Live Activity push. Pure, so tests can check it."""

    sandbox = app_environment == "development"
    host = apns_voip.SANDBOX_HOST if sandbox else apns_voip.PRODUCTION_HOST
    bundle_id = apns_voip.BUNDLE_IDS.get(
        app_environment, apns_voip.BUNDLE_IDS["production"]
    )
    headers = {
        "apns-push-type": "liveactivity",
        "apns-topic": f"{bundle_id}.push-type.liveactivity",
        "apns-priority": str(priority),
    }

    return f"{host}/3/device/{token}", headers, body


class ApnsLiveActivityHandler:
    name = "apns_live_activity"

    def send(self, *, token: str, app_environment: str, body: dict, priority: int):
        url, headers, payload = live_activity_request(
            token=token, app_environment=app_environment, body=body, priority=priority
        )
        headers["authorization"] = f"bearer {apns_voip._provider_token()}"

        try:
            with httpx.Client(http2=True, timeout=10.0) as client:
                response = client.post(
                    url, headers=headers, content=json.dumps(payload)
                )
        except httpx.HTTPError as exc:
            raise ProviderError(str(exc)) from exc

        if response.status_code == 200:
            return response.headers.get("apns-id", "")

        reason = apns_voip._reason(response)
        if response.status_code == 410 or reason in apns_voip.DEAD_TOKEN_REASONS:
            raise InvalidPushToken(f"apns {response.status_code} {reason}")
        if reason in {"ExpiredProviderToken", "InvalidProviderToken"}:
            cache.delete(apns_voip.TOKEN_CACHE_KEY)

        raise ProviderError(f"apns {response.status_code} {reason}")


class ConsoleLiveActivityHandler:
    """Logs instead of sending, until APNs is configured (local development)."""

    name = "console"

    def send(self, *, token: str, app_environment: str, body: dict, priority: int):
        event = body.get("aps", {}).get("event", "")
        logger.info(
            "live activity push (console) event=%s priority=%s", event, priority
        )
        return "console"


def get_handler():
    return (
        ApnsLiveActivityHandler() if is_configured() else ConsoleLiveActivityHandler()
    )
