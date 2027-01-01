"""Push registration for the signed-in phone (MOB-BE-30, MOB-PUSH-02).

User-level (no organisation in the path): a token belongs to the user and the
device session in the caller's access token (`dvc`). Only the mobile app
registers; each send checks the recipient's organisation.
"""

from uuid import UUID

from ninja import Router

from apps.common import rate_limits
from apps.common.client import client_for
from apps.common.security import UniversalAuthBearer
from apps.notifications.schemas import (
    LiveActivityOut,
    LiveActivityTokenIn,
    PushDeviceIn,
    PushDeviceOut,
    PushTestOut,
)
from apps.notifications.services.devices import (
    EndLiveActivityService,
    RegisterLiveActivityTokenService,
    RegisterPushDeviceService,
    SendTestPushService,
    UnregisterPushDeviceService,
)
from apps.notifications.utils import device_session

router = Router(tags=["notifications"], auth=UniversalAuthBearer(allow_api_keys=False))


@router.put("/devices", response=PushDeviceOut)
async def register_device(request, payload: PushDeviceIn):
    """Register or refresh this phone's push token and what it can receive.

    Used by: mobile app start, Settings > Notifications and Settings > Calls.
    """

    session_id = device_session(request)
    await rate_limits.check(request, "push_register", user_id=request.auth.user_id)
    client = client_for(request)

    return await RegisterPushDeviceService(
        user_id=request.auth.user_id,
        device_session_id=session_id,
        platform=client.platform,
        app_version=client.version,
        payload=payload,
    ).process()


@router.delete("/devices", response={204: None})
async def unregister_device(request):
    """Stop push notifications to this phone.

    Used by: no app calls it yet; signing out already stops pushes to that phone.
    """

    session_id = device_session(request)
    await UnregisterPushDeviceService(
        user_id=request.auth.user_id, device_session_id=session_id
    ).process()
    return 204, None


@router.post("/devices/test", response=PushTestOut)
async def send_test(request):
    """Settings → Notifications → "Send test notification": this phone only.

    Used by: mobile Settings > Notifications.
    """

    session_id = device_session(request)
    await rate_limits.check(request, "push_test", user_id=request.auth.user_id)
    return await SendTestPushService(
        user_id=request.auth.user_id, device_session_id=session_id
    ).process()


# --- Queue Live Activities (M12) --------------------------------------------------


@router.post("/live-activities/{activity_id}/token", response=LiveActivityOut)
async def register_activity_token(
    request, activity_id: UUID, payload: LiveActivityTokenIn
):
    """The phone started the activity the server asked for; here is its update token.

    Used by: mobile queue live activities, no screen of its own.
    """

    device_session(request)
    return await RegisterLiveActivityTokenService(
        user_id=request.auth.user_id, activity_id=activity_id, token=payload.token
    ).process()


@router.post("/live-activities/{activity_id}/end", response=LiveActivityOut)
async def end_activity(request, activity_id: UUID):
    """The person dismissed it: stop updating, and don't start it again for this
    breach (the restart cooldown applies).

    Used by: mobile queue live activities, when one is dismissed.
    """

    device_session(request)
    return await EndLiveActivityService(
        user_id=request.auth.user_id, activity_id=activity_id
    ).process()
