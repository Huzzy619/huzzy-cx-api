"""Firebase Cloud Messaging (HTTP v1) with a service-account token."""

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
from apps.notifications.messaging.http import json_id, post
from apps.notifications.messaging.notifications.schema import PushConfig

TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
TOKEN_CACHE_KEY = "messaging:fcm:access-token"
IID_IMPORT_URL = "https://iid.googleapis.com/iid/v1:batchImport"
logger = logging.getLogger(__name__)


def _service_account() -> dict:
    raw = str(getattr(settings, "FCM_JSON_STR", "") or "")
    if not raw:
        raise ProviderNotConfiguredError("FCM_JSON_STR is not set.")

    return json.loads(raw)


def _access_token(account: dict) -> str:
    cached = cache.get(TOKEN_CACHE_KEY)
    if cached:
        return cached

    now = int(time.time())
    assertion = jwt.encode(
        {
            "iss": account["client_email"],
            "scope": SCOPE,
            "aud": TOKEN_URL,
            "iat": now,
            "exp": now + 3600,
        },
        account["private_key"],
        algorithm="RS256",
    )

    response = post(
        "fcm",
        TOKEN_URL,
        data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        },
    )

    body = response.json()
    token = body["access_token"]
    cache.set(TOKEN_CACHE_KEY, token, timeout=int(body.get("expires_in", 3600)) - 60)

    return token


class FirebasePushHandler:
    name = "firebase"

    def send_push_notification(
        self, fcm_tokens: list[str], push_notification: PushConfig
    ) -> list[str]:
        account = _service_account()
        token = _access_token(account)
        url = (
            "https://fcm.googleapis.com/v1/projects/"
            f"{account['project_id']}/messages:send"
        )
        ids = []
        for device in fcm_tokens:
            response = post(
                self.name,
                url,
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "message": {
                        "token": device,
                        "notification": {
                            "title": push_notification.title,
                            "body": push_notification.text,
                        },
                        "data": {
                            key: str(value)
                            for key, value in push_notification.extra_data.items()
                        },
                    }
                },
            )
            ids.append(json_id(response, "name"))

        return ids

    # --- Mobile pushes (MOB-BE-31/32) ------------------------------------------

    def import_apns_token(
        self, apns_token: str, *, bundle_id: str, sandbox: bool
    ) -> str:
        """APNs device token → FCM registration token (FCM's APNs bridge)."""

        token = _access_token(_service_account())
        response = post(
            self.name,
            IID_IMPORT_URL,
            headers={"Authorization": f"Bearer {token}", "access_token_auth": "true"},
            json={
                "application": bundle_id,
                "sandbox": sandbox,
                "apns_tokens": [apns_token],
            },
        )

        results = response.json().get("results") or []
        first = results[0] if results else {}
        if first.get("status") != "OK" or not first.get("registration_token"):
            raise ProviderError("fcm apns import failed")

        return str(first["registration_token"])

    def send(self, device, message) -> str:
        account = _service_account()
        token = _access_token(account)
        url = (
            "https://fcm.googleapis.com/v1/projects/"
            f"{account['project_id']}/messages:send"
        )

        try:
            response = httpx.post(
                url,
                headers={"Authorization": f"Bearer {token}"},
                json={"message": fcm_message(device.token, message, device.platform)},
                timeout=10.0,
            )
        except httpx.HTTPError as exc:
            raise ProviderError(str(exc)) from exc

        if response.status_code < 400:
            return json_id(response, "name")
        if token_is_dead(response):
            raise InvalidPushToken(f"fcm {response.status_code}")

        logger.error("fcm rejected status=%s", response.status_code)
        raise ProviderError(f"fcm {response.status_code}")


def token_is_dead(response: httpx.Response) -> bool:
    """UNREGISTERED (404), or INVALID_ARGUMENT that names the token (400)."""

    if response.status_code == 404:
        return True

    try:
        error = response.json().get("error", {})
    except ValueError:
        return False

    details = error.get("details") or []
    codes = {d.get("errorCode") for d in details if isinstance(d, dict)}
    if "UNREGISTERED" in codes:
        return True

    return (
        response.status_code == 400 and "token" in str(error.get("message", "")).lower()
    )


def fcm_message(token: str, message, platform: str = "ios") -> dict:
    """FCM HTTP v1 message for one device: Android channel, iOS interruption level,
    collapse, expiry and badge (realtime-and-push.md §4–§6).

    Android visible pushes are data-only: the app's messaging service then draws
    them itself, which is the only way to get the category's action buttons
    (Accept / Decline, Acknowledge) and to replace one by ``tag``. A ``notification``
    block would be drawn by the system tray without buttons.
    """

    from apps.notifications.services.delivery.push import ANDROID_CHANNEL, IOS_LEVEL

    data = {key: str(value) for key, value in message.data.items()}

    android: dict = {
        "priority": "high"
        if message.push_class in ("time_sensitive", "ring")
        else "normal"
    }

    apns_headers: dict = {
        "apns-priority": "10" if message.push_class != "passive" else "5",
        "apns-push-type": "background" if message.data_only else "alert",
    }
    aps: dict = {}

    if message.data_only:
        aps["content-available"] = 1
        apns_headers["apns-priority"] = "5"
    else:
        aps["interruption-level"] = IOS_LEVEL[message.push_class]
        aps["sound"] = "default" if message.push_class != "passive" else None

        if message.category:
            aps["category"] = message.category
        if message.badge is not None:
            aps["badge"] = message.badge

    if message.collapse_key:
        android["collapse_key"] = message.collapse_key
        apns_headers["apns-collapse-id"] = message.collapse_key[:64]

    if message.ttl_seconds is not None:
        android["ttl"] = f"{message.ttl_seconds}s"
        apns_headers["apns-expiration"] = str(int(time.time()) + message.ttl_seconds)

    if platform == "android":
        if not message.data_only:
            # Keys expo-notifications reads (NotificationData, its FCM trigger).
            data.update(
                {
                    "title": message.title,
                    "message": message.body,
                    "channelId": ANDROID_CHANNEL[message.push_class],
                }
            )

            if message.category:
                data["categoryId"] = message.category
            if message.collapse_key:
                data["tag"] = message.collapse_key
            if message.badge is not None:
                data["badge"] = str(message.badge)
            if message.push_class == "passive":
                data["sound"] = "none"

        return {"token": token, "data": data, "android": android}

    body: dict = {
        "token": token,
        "data": data,
        "apns": {
            "headers": apns_headers,
            "payload": {"aps": {k: v for k, v in aps.items() if v is not None}},
        },
    }

    if not message.data_only:
        notification = {"title": message.title}

        if message.body:
            notification["body"] = message.body

        body["notification"] = notification

    return body
