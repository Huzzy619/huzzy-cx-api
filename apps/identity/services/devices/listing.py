"""Signed-in devices: list and revoke (MOB-BE-12, MOB-SEC-10)."""

import logging
import uuid

from django.db.models import Exists, OuterRef
from django.utils import timezone
from ninja.errors import HttpError

from apps.audit.models import SecurityAuditEvent
from apps.audit.services.security import record_security_event
from apps.common.db import atomic_core
from apps.common.request_meta import request_meta
from apps.identity.models import DeviceSession, UserSessionToken
from apps.identity.schemas import DeviceOut
from apps.identity.services.devices.sessions import revoke_device_family

logger = logging.getLogger(__name__)


def _live_devices(user_id):
    live_token = UserSessionToken.objects.filter(
        device_session=OuterRef("pk"),
        is_revoked=False,
        expires_at__gt=timezone.now(),
    )
    return (
        DeviceSession.objects.filter(user_id=user_id, revoked_at__isnull=True)
        .filter(Exists(live_token))
        .order_by("-last_seen_at")
    )


def _out(device: DeviceSession, current_id: str | None) -> DeviceOut:
    return DeviceOut(
        id=str(device.id),
        kind=device.kind,
        platform=device.platform,
        name=device.name,
        app_version=device.app_version,
        created_at=device.created_at.isoformat(),
        last_seen_at=device.last_seen_at.isoformat(),
        organisation_id=str(device.organisation_id) if device.organisation_id else None,
        current=str(device.id) == (current_id or ""),
        integrity=device.integrity,
    )


async def list_devices(*, user_id: str, current_id: str | None) -> list[DeviceOut]:
    """Devices with a live sign-in, most recently used first."""

    return [_out(device, current_id) async for device in _live_devices(user_id)]


@atomic_core
def _revoke(user_id: str, device_session_id: str) -> DeviceSession:
    device = (
        DeviceSession.objects.select_for_update()
        .filter(id=device_session_id, user_id=user_id)
        .first()
    )
    if device is None:
        raise HttpError(404, "Device not found.")

    revoke_device_family(device)
    return device


async def revoke_device(
    request, *, user_id: str, organisation_id: str, device_session_id: str
) -> None:
    """Sign a device out. Its refresh family dies now; an open app learns through a
    ``session.revoked`` frame and otherwise on its next refresh (401)."""

    try:
        uuid.UUID(device_session_id)
    except ValueError as exc:
        raise HttpError(404, "Device not found.") from exc

    device = await _revoke(user_id, device_session_id)
    await record_security_event(
        organisation_id=organisation_id,
        actor_id=user_id,
        action=SecurityAuditEvent.Action.SESSION_REVOKED,
        meta=request_meta(request),
        resource_type="DeviceSession",
        resource_id=str(device.id),
        payload={"reason": "device_revoked", "platform": device.platform},
    )

    from apps.notifications.services.delivery.push import push_session_revoked
    from apps.routing.screen_pop import publish_workspace_frame

    # The phone may be closed: a silent push makes it notice and sign out.
    await push_session_revoked(user_id, device.id)

    await publish_workspace_frame(
        organisation_id=organisation_id,
        frame="session.revoked",
        payload={"device_session_id": str(device.id)},
        user_id=user_id,
    )
