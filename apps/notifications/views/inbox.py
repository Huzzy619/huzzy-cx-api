"""Inbox and preferences for the signed-in user."""

from uuid import UUID

from django.utils import timezone
from ninja import Router
from ninja.pagination import paginate

from apps.common.exceptions import NotFoundError
from apps.common.http import kora_http
from apps.common.pagination import PageEnvelope
from apps.common.security import UniversalAuthBearer
from apps.notifications.models import NotificationPreference, PushDevice
from apps.notifications.schemas import (
    InboxOut,
    MarkAllReadOut,
    PreferenceIn,
    PreferenceOut,
)
from apps.notifications.utils import owned_inbox, parse_quiet_clock, preference_out

router = Router(tags=["notifications"], auth=UniversalAuthBearer())


@router.get("/preferences", response=PreferenceOut)
async def get_preferences(request):
    row = await NotificationPreference.objects.filter(
        organisation_id=request.auth.organisation_id,
        user_id=request.auth.user_id,
    ).afirst()
    return preference_out(row, await _push_devices(request))


@router.put("/preferences", response=PreferenceOut)
async def put_preferences(request, payload: PreferenceIn):
    row, _created = await NotificationPreference.objects.aupdate_or_create(
        organisation_id=request.auth.organisation_id,
        user_id=request.auth.user_id,
        defaults={
            "sms_opt_out": payload.sms_opt_out,
            "email_opt_out": payload.email_opt_out,
            **{
                field: value
                for field, value in (
                    ("push_opt_out", payload.push_opt_out),
                    ("lock_screen_details", payload.lock_screen_details),
                    ("queue_live_activity", payload.queue_live_activity),
                )
                if value is not None
            },
            "quiet_start": parse_quiet_clock(payload.quiet_start),
            "quiet_end": parse_quiet_clock(payload.quiet_end),
        },
    )
    return preference_out(row, await _push_devices(request))


async def _push_devices(request) -> int:
    """Web shows "No mobile devices registered" when this is 0."""

    return await PushDevice.objects.filter(
        user_id=request.auth.user_id,
        enabled=True,
        device_session__revoked_at__isnull=True,
    ).acount()


@router.get("", response=list[InboxOut])
@paginate(PageEnvelope)
async def list_notifications(request):
    return (
        owned_inbox(request)
        .filter(expires_at__gt=timezone.now())
        .order_by("-created_at", "id")
    )


@router.post("/read-all", response=MarkAllReadOut)
async def mark_all_read(request):
    """Mark every unread item of the signed-in user read; returns how many changed."""
    marked = await (
        owned_inbox(request)
        .filter(read_at__isnull=True)
        .aupdate(read_at=timezone.now(), updated_at=timezone.now())
    )
    return {"marked": marked}


@router.post("/{item_id}/read", response=InboxOut)
async def mark_read(request, item_id: UUID):
    row = await owned_inbox(request).filter(pk=item_id).afirst()
    if row is None:
        raise kora_http(NotFoundError("Notification not found."))
    if row.read_at is None:
        row.read_at = timezone.now()
        await row.asave(update_fields=["read_at", "updated_at"])
    return {
        "id": row.id,
        "title": row.title,
        "body": row.body,
        "payload": row.payload,
        "read_at": row.read_at,
        "created_at": row.created_at,
    }
