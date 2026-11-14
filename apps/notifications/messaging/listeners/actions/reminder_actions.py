"""Recurring nudges sent by the reminder beat tasks."""

from __future__ import annotations

from apps.notifications.messaging.context import frontend_url
from apps.notifications.messaging.listeners.actions.common import (
    first_name,
    payload_of,
)
from apps.notifications.messaging.notifications.manager import send_notification
from apps.notifications.messaging.notifications.schema import EmailConfig


async def send_mfa_setup_nudge(envelope: dict) -> None:
    from apps.identity.models import User

    payload = payload_of(envelope)
    user = await User.objects.filter(pk=payload.get("user_id"), is_active=True).afirst()
    if user is None:
        return
    await send_notification(
        user_id=user.id,
        contact=user.email,
        data={
            "first_name": first_name(user.full_name),
            "setup_url": frontend_url("setup-mfa"),
        },
        email_config=EmailConfig(
            template="reminders/mfa_setup_nudge",
            subject="Add a second step to sign in to Kora CX",
        ),
        dedupe_key=f"mfa-nudge:{user.id}:{payload.get('week') or ''}",
    )
