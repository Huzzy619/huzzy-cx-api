"""Push registration for the signed-in phone (MOB-BE-30, MOB-PUSH-02).

User-level (no organisation in the path): a token belongs to the user and the
device session in the caller's access token (`dvc`). Only the mobile app
registers; each send checks the recipient's organisation.
"""

import asyncio
from uuid import UUID

from django.core.cache import cache
from django.utils import timezone
from ninja import Router
from ninja.errors import HttpError

from apps.common import rate_limits
from apps.common.client import client_for
from apps.common.security import UniversalAuthBearer
from apps.notifications.messaging.exceptions import ProviderError
from apps.notifications.messaging.push.factory import PushNotificationSenderFactory
from apps.notifications.models import PushDevice, QueueLiveActivity
from apps.notifications.schemas import (
    LiveActivityOut,
    LiveActivityTokenIn,
    PushDeviceIn,
    PushDeviceOut,
    PushTestOut,
)
from apps.notifications.services.push import (
    STANDARD,
    PushMessage,
    _live_devices,
    _send,
)

router = Router(tags=["notifications"], auth=UniversalAuthBearer(allow_api_keys=False))
TEST_COOLDOWN_SECONDS = 10


def _device_session(request) -> str:
    if not client_for(request).is_mobile or not request.auth.device_session_id:
        raise HttpError(400, "Push registration is for the Kora mobile app.")
    return request.auth.device_session_id


@router.put("/devices", response=PushDeviceOut)
async def register_device(request, payload: PushDeviceIn):
    session_id = _device_session(request)
    await rate_limits.check(request, "push_register", user_id=request.auth.user_id)
    client = client_for(request)
    now = timezone.now()
    token = await _stored_token(payload, client.platform)
    row, _created = await PushDevice.objects.aupdate_or_create(
        device_session_id=session_id,
        token_kind=payload.token_kind,
        defaults={
            "user_id": request.auth.user_id,
            "platform": client.platform,
            "token": token,
            "app_environment": payload.app_environment,
            "app_version": client.version or "",
            "locale": payload.locale,
            "enabled": True,
            "last_registered_at": now,
            "failure_count": 0,
            "last_failure_at": None,
        },
    )
    # A reinstall gets a new install id (new device session) but may keep the
    # OS token: the old row must not keep receiving.
    await (
        PushDevice.objects.filter(token=token, token_kind=payload.token_kind)
        .exclude(pk=row.pk)
        .aupdate(enabled=False)
    )
    return row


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


@router.delete("/devices", response={204: None})
async def unregister_device(request):
    session_id = _device_session(request)
    await PushDevice.objects.filter(
        device_session_id=session_id, user_id=request.auth.user_id
    ).aupdate(enabled=False)
    return 204, None


@router.post("/devices/test", response=PushTestOut)
async def send_test(request):
    """Settings → Notifications → "Send test notification": this phone only."""

    session_id = _device_session(request)
    await rate_limits.check(request, "push_test", user_id=request.auth.user_id)
    if not await cache.aadd(
        f"push:test:{session_id}", "1", timeout=TEST_COOLDOWN_SECONDS
    ):
        raise HttpError(429, "Wait a few seconds before sending another test.")
    devices = await _live_devices(request.auth.user_id, device_session_id=session_id)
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


# --- Queue Live Activities (M12) --------------------------------------------------


async def _my_activity(request, activity_id) -> QueueLiveActivity:
    _device_session(request)
    activity = await QueueLiveActivity.objects.filter(
        pk=activity_id, user_id=request.auth.user_id
    ).afirst()
    if activity is None:
        raise HttpError(404, "Live Activity not found.")
    return activity


@router.post("/live-activities/{activity_id}/token", response=LiveActivityOut)
async def register_activity_token(
    request, activity_id: UUID, payload: LiveActivityTokenIn
):
    """The phone started the activity the server asked for; here is its update token."""

    activity = await _my_activity(request, activity_id)
    activity.update_token = payload.token
    await activity.asave(update_fields=["update_token", "updated_at"])
    return {"id": str(activity.id), "status": activity.status}


@router.post("/live-activities/{activity_id}/end", response=LiveActivityOut)
async def end_activity(request, activity_id: UUID):
    """The person dismissed it: stop updating, and don't start it again for this
    breach (the restart cooldown applies)."""

    from apps.notifications.services.live_activity import dismiss

    activity = await _my_activity(request, activity_id)
    await dismiss(activity)
    return {"id": str(activity.id), "status": activity.status}
