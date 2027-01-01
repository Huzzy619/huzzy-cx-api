"""Put a message in someone's notifications: the bell, a toast if they're
online, and their phone (the same delivery approvals use)."""

import logging
from datetime import timedelta

from django.utils import timezone

logger = logging.getLogger(__name__)

INBOX_DAYS = 30


async def send_to_inbox(
    *,
    organisation_id,
    user_id,
    title: str,
    body: str,
    payload: dict,
    push: bool = True,
) -> str:
    """Record the inbox item, then deliver it (``push`` off: the bell and
    the toast only). Returns the item's id. Delivery failures are logged:
    the item is in the bell either way."""

    from apps.notifications.models import NotificationInboxItem
    from apps.notifications.services.delivery.dispatch import deliver_notification
    from apps.routing.screen_pop import publish_workspace_frame

    item = await NotificationInboxItem.objects.acreate(
        organisation_id=organisation_id,
        user_id=user_id,
        title=title[:255],
        body=body,
        payload=payload,
        expires_at=timezone.now() + timedelta(days=INBOX_DAYS),
    )

    await publish_workspace_frame(
        organisation_id=organisation_id,
        frame="notification.toast",
        payload={"inbox_id": str(item.id), "title": item.title, "body": body},
        user_id=user_id,
    )

    if not push:
        return str(item.id)

    try:
        await deliver_notification(
            inbox_item_id=item.id, organisation_id=organisation_id
        )
    except Exception:  # noqa: BLE001 - the bell has it; a phone failure is not fatal
        logger.warning("inbox push failed item=%s", item.id, exc_info=True)

    return str(item.id)
