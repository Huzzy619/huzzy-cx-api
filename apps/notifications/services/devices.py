"""Push device registration, test sends and Queue Live Activity tokens."""

import asyncio
from typing import Any

from django.core.cache import cache
from django.utils import timezone
from ninja.errors import HttpError

from apps.common.base_service import BaseService
from apps.notifications.messaging.exceptions import ProviderError
from apps.notifications.messaging.push.factory import PushNotificationSenderFactory
from apps.notifications.models import PushDevice, QueueLiveActivity
from apps.notifications.repositories import (
    push_device_repository,
    queue_live_activity_repository,
)
from apps.notifications.schemas import PushDeviceIn
from apps.notifications.services.delivery.push import (
    STANDARD,
    PushMessage,
    _live_devices,
    _send,
)

TEST_COOLDOWN_SECONDS = 10


async def _stored_token(payload: PushDeviceIn, platform: str | None) -> str:
    """The token we keep: VoIP tokens as they are (sent to Apple directly), alert
    tokens as FCM tokens."""

    if payload.token_kind in (
        PushDevice.TokenKind.APNS_VOIP,
        PushDevice.TokenKind.LIVE_ACTIVITY,
    ):
        if platform != "ios":
            raise HttpError(
                400, "VoIP and Live Activity tokens come from iPhones only."
            )
        return payload.token

    if payload.native_kind == "fcm":
        return payload.token
    if platform != "ios" or not payload.bundle_id:
        raise HttpError(400, "APNs tokens need an iOS client and its bundle id.")

    handler = PushNotificationSenderFactory.get_push_provider()

    try:
        return await asyncio.to_thread(
            handler.import_apns_token,
            payload.token,
            bundle_id=payload.bundle_id,
            # Development builds use the APNs sandbox.
            sandbox=payload.app_environment == "development",
        )
    except ProviderError as exc:
        raise HttpError(503, "Couldn't register for notifications. Try again.") from exc


class RegisterPushDeviceService(BaseService):
    def __init__(
        self,
        *,
        user_id,
        device_session_id: str,
        platform: str | None,
        app_version: str | None,
        payload: PushDeviceIn,
    ):
        self.user_id = user_id
        self.device_session_id = device_session_id
        self.platform = platform
        self.app_version = app_version
        self.payload = payload

    async def process(self, *args: Any, **kwargs: Any) -> PushDevice:
        payload = self.payload
        now = timezone.now()
        token = await _stored_token(payload, self.platform)
        row = await push_device_repository.aregister(
            device_session_id=self.device_session_id,
            token_kind=payload.token_kind,
            defaults={
                "user_id": self.user_id,
                "platform": self.platform,
                "token": token,
                "app_environment": payload.app_environment,
                "app_version": self.app_version or "",
                "locale": payload.locale,
                "enabled": True,
                "last_registered_at": now,
                "failure_count": 0,
                "last_failure_at": None,
            },
        )

        # A reinstall gets a new install id (new device session) but may keep the
        # OS token: the old row must not keep receiving.
        await push_device_repository.adisable_token_elsewhere(
            token=token, token_kind=payload.token_kind, keep_pk=row.pk
        )

        return row


class UnregisterPushDeviceService(BaseService):
    def __init__(self, *, user_id, device_session_id: str):
        self.user_id = user_id
        self.device_session_id = device_session_id

    async def process(self, *args: Any, **kwargs: Any) -> None:
        await push_device_repository.adisable_for_session(
            device_session_id=self.device_session_id, user_id=self.user_id
        )


class SendTestPushService(BaseService):
    """Settings → Notifications → "Send test notification": this phone only."""

    def __init__(self, *, user_id, device_session_id: str):
        self.user_id = user_id
        self.device_session_id = device_session_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        session_id = self.device_session_id
        if not await cache.aadd(
            f"push:test:{session_id}", "1", timeout=TEST_COOLDOWN_SECONDS
        ):
            raise HttpError(429, "Wait a few seconds before sending another test.")

        devices = await _live_devices(self.user_id, device_session_id=session_id)
        if not devices:
            raise HttpError(404, "This phone isn't registered for notifications yet.")

        result = await _send(
            devices,
            PushMessage(
                title="Test notification",
                body="Notifications from Kora reach this phone.",
                data={
                    "v": "1",
                    "type": "push.test",
                    "class": STANDARD,
                    "route": "kora://app/notifications",
                },
                push_class=STANDARD,
                category="ALERT",
                ttl_seconds=300,
            ),
        )

        return {"sent": result.sent, "provider": result.provider}


async def _my_activity(*, user_id, activity_id) -> QueueLiveActivity:
    activity = await queue_live_activity_repository.afor_user(
        activity_id=activity_id, user_id=user_id
    )
    if activity is None:
        raise HttpError(404, "Live Activity not found.")

    return activity


class RegisterLiveActivityTokenService(BaseService):
    def __init__(self, *, user_id, activity_id, token: str):
        self.user_id = user_id
        self.activity_id = activity_id
        self.token = token

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        activity = await _my_activity(
            user_id=self.user_id, activity_id=self.activity_id
        )
        activity.update_token = self.token
        await activity.asave(update_fields=["update_token", "updated_at"])

        return {"id": str(activity.id), "status": activity.status}


class EndLiveActivityService(BaseService):
    """The person dismissed it: stop updating, and don't start it again for this
    breach (the restart cooldown applies)."""

    def __init__(self, *, user_id, activity_id):
        self.user_id = user_id
        self.activity_id = activity_id

    async def process(self, *args: Any, **kwargs: Any) -> dict:
        from apps.notifications.services.delivery.live_activity import dismiss

        activity = await _my_activity(
            user_id=self.user_id, activity_id=self.activity_id
        )
        await dismiss(activity)

        return {"id": str(activity.id), "status": activity.status}
