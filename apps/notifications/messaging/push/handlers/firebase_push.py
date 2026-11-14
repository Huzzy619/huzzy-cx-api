"""Firebase Cloud Messaging (HTTP v1) with a service-account token."""

from __future__ import annotations

import json
import time

import jwt
from django.conf import settings
from django.core.cache import cache

from apps.notifications.messaging.exceptions import ProviderNotConfiguredError
from apps.notifications.messaging.http import json_id, post
from apps.notifications.messaging.notifications.schema import PushConfig

TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
TOKEN_CACHE_KEY = "messaging:fcm:access-token"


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
