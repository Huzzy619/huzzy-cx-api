"""Inbox and preferences for the signed-in user."""

from __future__ import annotations

from datetime import datetime, time
from uuid import UUID

from django.utils import timezone
from ninja import Router, Schema
from ninja.errors import HttpError
from ninja.pagination import paginate

from apps.common.exceptions import NotFoundError
from apps.common.pagination import PageEnvelope
from apps.common.security import UniversalAuthBearer
from apps.notifications.models import NotificationInboxItem, NotificationPreference

router = Router(tags=["notifications"], auth=UniversalAuthBearer())


class InboxOut(Schema):
    id: UUID
    title: str
    body: str
    payload: dict
    read_at: datetime | None
    created_at: datetime


class PreferenceIn(Schema):
    sms_opt_out: bool = False
    email_opt_out: bool = False
    quiet_start: str | None = None
    quiet_end: str | None = None


class PreferenceOut(Schema):
    sms_opt_out: bool
    email_opt_out: bool
    quiet_start: str | None
    quiet_end: str | None


def _http(exc: NotFoundError) -> HttpError:
    return HttpError(exc.http_status, exc.message)


def _owned(request):
    return NotificationInboxItem.objects.filter(
        organisation_id=request.auth.organisation_id,
        user_id=request.auth.user_id,
    )


def _clock(value: str | None) -> time | None:
    if not value:
        return None
    try:
        parsed = datetime.strptime(value, "%H:%M")
    except ValueError as exc:
        raise HttpError(400, "Quiet hours use HH:MM.") from exc
    return parsed.time()


def _preference_out(row: NotificationPreference | None) -> dict:
    if row is None:
        return {
            "sms_opt_out": False,
            "email_opt_out": False,
            "quiet_start": None,
            "quiet_end": None,
        }
    return {
        "sms_opt_out": row.sms_opt_out,
        "email_opt_out": row.email_opt_out,
        "quiet_start": row.quiet_start.strftime("%H:%M") if row.quiet_start else None,
        "quiet_end": row.quiet_end.strftime("%H:%M") if row.quiet_end else None,
    }


@router.get("/preferences", response=PreferenceOut)
async def get_preferences(request):
    row = await NotificationPreference.objects.filter(
        organisation_id=request.auth.organisation_id,
        user_id=request.auth.user_id,
    ).afirst()
    return _preference_out(row)


@router.put("/preferences", response=PreferenceOut)
async def put_preferences(request, payload: PreferenceIn):
    row, _created = await NotificationPreference.objects.aupdate_or_create(
        organisation_id=request.auth.organisation_id,
        user_id=request.auth.user_id,
        defaults={
            "sms_opt_out": payload.sms_opt_out,
            "email_opt_out": payload.email_opt_out,
            "quiet_start": _clock(payload.quiet_start),
            "quiet_end": _clock(payload.quiet_end),
        },
    )
    return _preference_out(row)


@router.get("", response=list[InboxOut])
@paginate(PageEnvelope)
async def list_notifications(request):
    return (
        _owned(request)
        .filter(expires_at__gt=timezone.now())
        .order_by("-created_at", "id")
    )


@router.post("/{item_id}/read", response=InboxOut)
async def mark_read(request, item_id: UUID):
    row = await _owned(request).filter(pk=item_id).afirst()
    if row is None:
        raise _http(NotFoundError("Notification not found."))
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
