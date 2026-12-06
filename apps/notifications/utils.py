"""Small helpers for notification HTTP views."""

from datetime import datetime, time
from typing import Any

from ninja.errors import HttpError

from apps.notifications.models import NotificationInboxItem, NotificationPreference


def owned_inbox(request: Any):
    return NotificationInboxItem.objects.filter(
        organisation_id=request.auth.organisation_id,
        user_id=request.auth.user_id,
    )


def parse_quiet_clock(value: str | None) -> time | None:
    if not value:
        return None
    try:
        parsed = datetime.strptime(value, "%H:%M")
    except ValueError as exc:
        raise HttpError(400, "Quiet hours use HH:MM.") from exc
    return parsed.time()


def preference_out(
    row: NotificationPreference | None, push_devices: int = 0
) -> dict[str, Any]:
    if row is None:
        return {
            "sms_opt_out": False,
            "email_opt_out": False,
            "push_opt_out": False,
            "lock_screen_details": False,
            "queue_live_activity": False,
            "push_devices": push_devices,
            "quiet_start": None,
            "quiet_end": None,
        }
    return {
        "sms_opt_out": row.sms_opt_out,
        "email_opt_out": row.email_opt_out,
        "push_opt_out": row.push_opt_out,
        "lock_screen_details": row.lock_screen_details,
        "queue_live_activity": row.queue_live_activity,
        "push_devices": push_devices,
        "quiet_start": row.quiet_start.strftime("%H:%M") if row.quiet_start else None,
        "quiet_end": row.quiet_end.strftime("%H:%M") if row.quiet_end else None,
    }
